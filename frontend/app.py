import json
import logging
import os
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import jwt
import requests
from flask import Flask, abort, jsonify, render_template, request
from google.api_core import exceptions as gexc
from google.cloud import compute_v1
from mcstatus import JavaServer
from werkzeug.middleware.proxy_fix import ProxyFix

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("panel")

HERE = Path(__file__).parent

PROJECT = os.environ["GCP_PROJECT"]
ZONE = os.environ["GCP_ZONE"]
REPO_OWNER = os.environ.get("GITHUB_REPO_OWNER", "axiomeye")
REPO_NAME = os.environ.get("GITHUB_REPO_NAME", "aria-minecraft-server-iac")
GH_APP_ID = os.environ["GH_APP_ID"]
GH_APP_INSTALLATION_ID = os.environ["GH_APP_INSTALLATION_ID"]
GH_APP_PRIVATE_KEY = os.environ["GH_APP_PRIVATE_KEY"]
PAYPAL_URL = os.environ.get("PAYPAL_URL", "")
GITHUB_API = "https://api.github.com"


def load_worlds(path):
    """Read worlds.json from aria-minecraft-server-iac, the single list of worlds.

    The image build downloads it from GitHub Pages (see Dockerfile). Set
    WORLDS_FILE to point elsewhere, e.g. for tests or local development.
    """
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    return {
        key: {
            "label": w["label"],
            "version": w["mc_version"],
            "instance": w["instance_name"],
            "accent": w["accent"],
            "icon": w["icon"],
        }
        for key, w in raw.items()
    }


WORLDS = load_worlds(os.environ.get("WORLDS_FILE", HERE / "worlds.json"))
DEFAULT_WORLD = next(iter(WORLDS))
PHRASES = [l.strip() for l in (HERE / "phrases.txt").read_text(encoding="utf-8").splitlines() if l.strip()]
EVENTS = {"start": "create-infr", "stop": "destroy-infr"}
EMPTY_PLAYERS = {"players_online": 0, "players_max": 0, "player_names": []}

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)


def world_or_404(name):
    """Reject unknown worlds outright. Falling back to a default would let a
    typo in a URL start or report on the wrong server."""
    if name not in WORLDS:
        abort(404, description=f"unknown world {name!r}")
    return name


def get_user():
    header = request.headers.get("X-Goog-Authenticated-User-Email", "")
    return header.split(":")[-1].strip()


# ── Minecraft and Compute status ────────────────────────────────────────────

def minecraft_players(ip):
    """Players from the server list ping, or None if Java isn't answering yet."""
    try:
        resp = JavaServer.lookup(f"{ip}:25565", timeout=5).status()
    except Exception:
        return None
    return {
        "players_online": resp.players.online,
        "players_max": resp.players.max,
        "player_names": [p.name for p in (resp.players.sample or [])],
    }


def server_status(instance):
    """Return (status, ip, players) for a world's VM.

    A VM that doesn't exist is "stopped": that is the normal idle state, since
    worlds are destroyed when empty. Any other failure is "unknown" and logged.
    Reporting it as "stopped" would invite players to press Start on a server
    that may be running.
    """
    try:
        inst = compute_v1.InstancesClient().get(project=PROJECT, zone=ZONE, instance=instance)
    except gexc.NotFound:
        return "stopped", None, dict(EMPTY_PLAYERS)
    except Exception:
        log.exception("compute status failed for %s", instance)
        return "unknown", None, dict(EMPTY_PLAYERS)

    ip = next(
        (ac.nat_i_p for ni in inst.network_interfaces for ac in ni.access_configs if ac.nat_i_p),
        None,
    )
    status = inst.status.lower()
    if status == "running" and ip:
        players = minecraft_players(ip)
        if players is None:
            return "spinning_up", ip, dict(EMPTY_PLAYERS)
        return status, ip, players
    return status, ip, dict(EMPTY_PLAYERS)


# ── GitHub ──────────────────────────────────────────────────────────────────

class InstallationToken:
    """GitHub App installation token, reused until shortly before it expires.

    Tokens last an hour; minting one per request cost an extra round trip on
    every status poll.
    """

    REFRESH_MARGIN_S = 300

    def __init__(self):
        self._lock = threading.Lock()
        self._token = None
        self._expires_at = 0.0

    def get(self):
        with self._lock:
            if self._token is None or time.time() > self._expires_at - self.REFRESH_MARGIN_S:
                self._token, self._expires_at = self._mint()
            return self._token

    @staticmethod
    def _mint():
        now = int(time.time())
        app_jwt = jwt.encode(
            {"iat": now - 60, "exp": now + 540, "iss": GH_APP_ID},
            GH_APP_PRIVATE_KEY,
            algorithm="RS256",
        )
        resp = requests.post(
            f"{GITHUB_API}/app/installations/{GH_APP_INSTALLATION_ID}/access_tokens",
            headers={"Authorization": f"Bearer {app_jwt}", "Accept": "application/vnd.github+json"},
            timeout=10,
        )
        if not resp.ok:
            log.error("GitHub token exchange failed: %s %s", resp.status_code, resp.text)
            resp.raise_for_status()
        # Installation tokens are valid for one hour.
        return resp.json()["token"], time.time() + 3600


installation_token = InstallationToken()


def github(method, path, **kwargs):
    return requests.request(
        method,
        f"{GITHUB_API}/repos/{REPO_OWNER}/{REPO_NAME}{path}",
        headers={"Authorization": f"Bearer {installation_token.get()}", "Accept": "application/vnd.github+json"},
        timeout=10,
        **kwargs,
    )


def trigger(event_type, world):
    resp = github("POST", "/dispatches", json={"event_type": event_type, "client_payload": {"world": world}})
    if not resp.ok:
        log.error("GitHub dispatch failed: %s %s", resp.status_code, resp.text)
        resp.raise_for_status()


def create_run_status(world):
    """Status of the most recent *create* run for this world, or None.

    The runs API cannot filter on client_payload, so the workflows put the
    world in run-name ("create infrastructure [cobblemon]"), which comes back
    as display_title. Only create runs count: a destroy or preemption run in
    progress must not make a world look like it is starting.
    """
    title = f"create infrastructure [{world}]"
    try:
        resp = github("GET", "/actions/runs", params={"event": "repository_dispatch", "per_page": 20})
        resp.raise_for_status()
    except Exception:
        log.exception("GitHub runs lookup failed")
        return None
    for run in resp.json().get("workflow_runs", []):
        if run.get("display_title") == title:
            return {"status": run.get("status"), "conclusion": run.get("conclusion"), "html_url": run.get("html_url")}
    return None


def world_status(world):
    status, ip, players = server_status(WORLDS[world]["instance"])
    workflow = create_run_status(world) if status != "running" else None
    return {"world": world, "status": status, "ip": ip, "workflow": workflow, **players}


# ── Routes ──────────────────────────────────────────────────────────────────

@app.get("/")
def index():
    world = world_or_404(request.args.get("world", DEFAULT_WORLD))
    s = world_status(world)
    return render_template(
        "index.html",
        user=get_user(), phrase=random.choice(PHRASES), paypal_url=PAYPAL_URL,
        worlds=WORLDS, world=world, status=s["status"], ip=s["ip"], workflow=s["workflow"],
    )


@app.get("/api/status")
def api_status():
    return jsonify(world_status(world_or_404(request.args.get("world", DEFAULT_WORLD))))


@app.get("/api/status/all")
def api_status_all():
    """Every world at once for the landing cards. Checked in parallel: each
    check can wait up to 5s on the Minecraft ping."""
    with ThreadPoolExecutor(max_workers=len(WORLDS)) as pool:
        results = dict(zip(WORLDS, pool.map(lambda w: server_status(WORLDS[w]["instance"]), WORLDS)))
    return jsonify({
        name: {"status": status, "ip": ip, "label": WORLDS[name]["label"], "version": WORLDS[name]["version"], **players}
        for name, (status, ip, players) in results.items()
    })


@app.post("/action/<world>/<name>")
def action(world, name):
    world = world_or_404(world)
    if name not in EVENTS:
        abort(404, description=f"unknown action {name!r}")
    try:
        trigger(EVENTS[name], world)
    except Exception:
        log.exception("failed to trigger %s for %s", name, world)
        return jsonify({"error": f"could not {name} {world}"}), 502
    log.info("%s requested %s for %s", get_user() or "unknown user", name, world)
    # Only called from fetch() in panel.js, which ignores the body; a redirect
    # made the browser render the whole page again for nothing.
    return jsonify({"world": world, "requested": name}), 202


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8080)))
