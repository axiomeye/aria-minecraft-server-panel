import json
from types import SimpleNamespace

import pytest
from google.api_core import exceptions as gexc


@pytest.fixture(scope="session")
def app_module(tmp_path_factory):
    import os

    worlds = {
        "alpha": {"label": "Alpha", "mc_version": "1.0", "instance_name": "alpha-vm",
                  "disk_name": "alpha-disk", "disk_size_gb": 10, "accent": "1, 2, 3", "icon": "A"},
        "beta": {"label": "Beta", "mc_version": "2.0", "instance_name": "beta-vm",
                 "disk_name": "beta-disk", "disk_size_gb": 10, "accent": "4, 5, 6", "icon": "B"},
    }
    path = tmp_path_factory.mktemp("cfg") / "worlds.json"
    path.write_text(json.dumps(worlds), encoding="utf-8")
    os.environ.update({
        "WORLDS_FILE": str(path), "GCP_PROJECT": "p", "GCP_ZONE": "z",
        "GH_APP_ID": "1", "GH_APP_INSTALLATION_ID": "2", "GH_APP_PRIVATE_KEY": "unused",
    })
    import app
    return app


@pytest.fixture
def client(app_module, monkeypatch):
    # No test may reach GitHub or GCP.
    monkeypatch.setattr(app_module, "create_run_status", lambda world: None)
    return app_module.app.test_client()


def fake_instance(status="RUNNING", ip="1.2.3.4"):
    ac = SimpleNamespace(nat_i_p=ip)
    return SimpleNamespace(status=status, network_interfaces=[SimpleNamespace(access_configs=[ac])])


def patch_compute(monkeypatch, app_module, result):
    class Client:
        def get(self, **kwargs):
            if isinstance(result, Exception):
                raise result
            return result
    monkeypatch.setattr(app_module.compute_v1, "InstancesClient", Client)


# ── World config ──

def test_worlds_loaded_from_file(app_module):
    assert list(app_module.WORLDS) == ["alpha", "beta"]
    assert app_module.WORLDS["beta"] == {
        "label": "Beta", "version": "2.0", "instance": "beta-vm", "accent": "4, 5, 6", "icon": "B",
    }
    assert app_module.DEFAULT_WORLD == "alpha"


# ── Unknown worlds and actions are rejected, never defaulted ──

def test_unknown_world_action_is_404_and_triggers_nothing(client, app_module, monkeypatch):
    calls = []
    monkeypatch.setattr(app_module, "trigger", lambda *a: calls.append(a))
    assert client.post("/action/typo/start").status_code == 404
    assert calls == []


def test_unknown_action_is_404(client, app_module, monkeypatch):
    calls = []
    monkeypatch.setattr(app_module, "trigger", lambda *a: calls.append(a))
    assert client.post("/action/alpha/explode").status_code == 404
    assert calls == []


def test_unknown_world_status_is_404(client):
    assert client.get("/api/status?world=typo").status_code == 404
    assert client.get("/?world=typo").status_code == 404


def test_start_dispatches_create_for_that_world(client, app_module, monkeypatch):
    calls = []
    monkeypatch.setattr(app_module, "trigger", lambda *a: calls.append(a))
    resp = client.post("/action/beta/start")
    assert resp.status_code == 202
    assert calls == [("create-infr", "beta")]


def test_failed_dispatch_returns_502(client, app_module, monkeypatch):
    def boom(*a):
        raise RuntimeError("github down")
    monkeypatch.setattr(app_module, "trigger", boom)
    assert client.post("/action/alpha/start").status_code == 502


# ── Status mapping ──

def test_missing_vm_is_stopped(app_module, monkeypatch):
    patch_compute(monkeypatch, app_module, gexc.NotFound("gone"))
    assert app_module.server_status("alpha-vm")[0] == "stopped"


def test_compute_error_is_unknown_not_stopped(app_module, monkeypatch):
    patch_compute(monkeypatch, app_module, gexc.PermissionDenied("nope"))
    status, ip, _ = app_module.server_status("alpha-vm")
    assert (status, ip) == ("unknown", None)


def test_running_vm_without_java_is_spinning_up(app_module, monkeypatch):
    patch_compute(monkeypatch, app_module, fake_instance())
    monkeypatch.setattr(app_module, "minecraft_players", lambda ip: None)
    assert app_module.server_status("alpha-vm")[:2] == ("spinning_up", "1.2.3.4")


def test_running_vm_with_java_reports_players(app_module, monkeypatch):
    patch_compute(monkeypatch, app_module, fake_instance())
    players = {"players_online": 2, "players_max": 10, "player_names": ["a", "b"]}
    monkeypatch.setattr(app_module, "minecraft_players", lambda ip: players)
    assert app_module.server_status("alpha-vm") == ("running", "1.2.3.4", players)


def test_status_all_covers_every_world(client, app_module, monkeypatch):
    monkeypatch.setattr(app_module, "server_status", lambda inst: ("stopped", None, dict(app_module.EMPTY_PLAYERS)))
    data = client.get("/api/status/all").get_json()
    assert set(data) == {"alpha", "beta"}
    assert data["beta"]["label"] == "Beta"


def test_index_renders_icon_and_accent(client, app_module, monkeypatch):
    monkeypatch.setattr(app_module, "server_status", lambda inst: ("stopped", None, dict(app_module.EMPTY_PLAYERS)))
    html = client.get("/").get_data(as_text=True)
    assert 'style="--accent: 4, 5, 6"' in html
    assert '"world": "alpha"' in html or '"world":"alpha"' in html


# ── GitHub ──

def test_only_create_runs_count(app_module, monkeypatch):
    runs = {"workflow_runs": [
        {"display_title": "destroy infrastructure [alpha]", "status": "in_progress"},
        {"display_title": "report preemption [alpha]", "status": "in_progress"},
        {"display_title": "create infrastructure [beta]", "status": "queued"},
        {"display_title": "create infrastructure [alpha]", "status": "completed", "conclusion": "success"},
    ]}
    resp = SimpleNamespace(json=lambda: runs, raise_for_status=lambda: None)
    monkeypatch.setattr(app_module, "github", lambda *a, **k: resp)
    assert app_module.create_run_status("alpha")["status"] == "completed"


def test_installation_token_is_reused_until_near_expiry(app_module, monkeypatch):
    minted = []
    clock = {"now": 1000.0}
    monkeypatch.setattr(app_module.time, "time", lambda: clock["now"])

    def mint():
        minted.append(clock["now"])
        return f"tok{len(minted)}", clock["now"] + 3600
    tok = app_module.InstallationToken()
    monkeypatch.setattr(tok, "_mint", mint)

    assert tok.get() == "tok1"
    clock["now"] += 3000          # 10 min left: still reused
    assert tok.get() == "tok1"
    clock["now"] += 400           # inside the 5 min margin: refreshed
    assert tok.get() == "tok2"
