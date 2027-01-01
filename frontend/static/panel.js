// Server-rendered state; see the #boot block in index.html.
const BOOT = JSON.parse(document.getElementById('boot').textContent);
const WORLDS = BOOT.worlds;
const currentWorld = BOOT.world;

// ── View switching ──────────────────────────────────────────────────
const landingView = document.getElementById('view-landing');
const panelView   = document.getElementById('view-panel');

function enterPanel() {
  landingView.classList.add('hidden');
  panelView.classList.remove('hidden');
  panelView.style.animation = 'none';
  void panelView.offsetWidth;
  panelView.style.animation = '';

  // Show welcome toast
  const toast = document.getElementById('welcome-toast');
  const toastName = document.getElementById('toast-world-name');
  const label = WORLDS[currentWorld] ? WORLDS[currentWorld].label : 'AriA';
  toastName.textContent = label;
  toast.style.animation = 'none';
  void toast.offsetWidth;
  toast.style.animation = '';
}
function exitPanel(e) {
  if (e) e.preventDefault();
  panelView.classList.add('hidden');
  landingView.classList.remove('hidden');
  landingView.style.animation = 'none';
  void landingView.offsetWidth;
  landingView.style.animation = '';
}

// A ?world= parameter means we arrived from the world dropdown, so go
// straight to the panel instead of making the user click through again.
if (new URLSearchParams(window.location.search).has('world')) {
  enterPanel();
}

// ── Landing dashboard: live world cards ─────────────────────────────
(function () {
  const TRANSITIONAL = new Set(['staging', 'provisioning', 'repairing', 'stopping']);
  const cards = document.querySelectorAll('.world-card[data-world]');
  if (!cards.length) return;

  function statusLabel(s) {
    if (s === 'running')    return 'ONLINE';
    if (s === 'spinning_up') return 'SPINNING UP';
    if (TRANSITIONAL.has(s)) return s.toUpperCase();
    if (s === 'unknown')     return 'UNKNOWN';
    return 'OFFLINE';
  }
  function statusClass(s) {
    if (s === 'running')    return 'running';
    if (s === 'spinning_up') return 'spinning-up';
    if (TRANSITIONAL.has(s) || s === 'unknown') return 'staging';
    return 'stopped';
  }

  function applyCard(card, d) {
    const badge     = card.querySelector('[data-status]');
    const text      = card.querySelector('[data-status-text]');
    const playersEl = card.querySelector('[data-players]');
    const namesEl   = card.querySelector('[data-player-names]');

    badge.className = 'wc-status ' + statusClass(d.status);
    text.textContent = statusLabel(d.status);

    if (d.status === 'running' && d.players_online > 0) {
      playersEl.textContent = d.players_online + '/' + d.players_max + ' online';
      playersEl.classList.add('has-players');
      namesEl.textContent = d.player_names.join(', ');
    } else if (d.status === 'running') {
      playersEl.textContent = '0/' + d.players_max + ' online';
      playersEl.classList.remove('has-players');
      namesEl.textContent = '';
    } else {
      playersEl.textContent = '';
      playersEl.classList.remove('has-players');
      namesEl.textContent = '';
    }
  }

  function refreshAll() {
    fetch('/api/status/all', { credentials: 'same-origin' })
      .then(r => r.ok ? r.json() : null)
      .then(data => {
        if (!data) return;
        cards.forEach(card => {
          const w = card.getAttribute('data-world');
          if (data[w]) applyCard(card, data[w]);
        });
      })
      .catch(() => {});
  }

  // Initial fetch + 15s refresh
  refreshAll();
  setInterval(refreshAll, 15000);
})();

// ── Get Started modal ───────────────────────────────────────────────
const gsBackdrop = document.getElementById('gs-backdrop');
function showGsModal(e) { if (e) e.preventDefault(); gsBackdrop.classList.add('visible'); }
function hideGsModal() { gsBackdrop.classList.remove('visible'); }
gsBackdrop.addEventListener('click', function(e) { if (e.target === gsBackdrop) hideGsModal(); });

// ── Popups ──────────────────────────────────────────────────────────
const backdrop = document.getElementById('ready-backdrop');
function showPopup() { backdrop.classList.add('visible'); }
function dismissPopup() { backdrop.classList.remove('visible'); }

const mcReadyBackdrop = document.getElementById('mc-ready-backdrop');
let mcReadyShown = false;
function showMcReadyPopup(ip) {
  if (mcReadyShown) return;
  mcReadyShown = true;
  document.getElementById('ready-ip').textContent = ip ? ip + ':25565' : '';
  mcReadyBackdrop.classList.add('visible');
}
function dismissMcReadyPopup() { mcReadyBackdrop.classList.remove('visible'); }


const confirmBackdrop = document.getElementById('confirm-backdrop');
function showConfirmPopup() {
  const worldLabel = WORLDS[currentWorld] ? WORLDS[currentWorld].label : currentWorld;
  document.getElementById('confirm-world-name').textContent = worldLabel;
  confirmBackdrop.classList.add('visible');
}
function dismissConfirmPopup(e) { if(e) e.preventDefault(); confirmBackdrop.classList.remove('visible'); }

// ── Status polling ─────────────────────────────────────────────────
(function () {
  const POLL_MS = 10_000;
  const TRANSITIONAL = new Set(['staging', 'provisioning', 'repairing', 'stopping']);

  const badgeEl    = document.getElementById('status-badge');
  const statusTxt  = document.getElementById('status-text');
  const ipEl       = document.getElementById('ip-display');
  const progressEl = document.getElementById('progress-wrap');
  const startBtn   = document.getElementById('btn-start');

  let timer = null;
  // Track previous status to detect the transition to running
  let prevStatus = BOOT.status;

  function isSpinningUp(status, workflow) {
    if (status === 'spinning_up') return true;
    return status !== 'running'
      && !TRANSITIONAL.has(status)
      && workflow
      && (workflow.status === 'in_progress' || workflow.status === 'queued');
  }

  function needsPolling(status, ip, workflow) {
    return !ip || status !== 'running' || isSpinningUp(status, workflow);
  }

  function applyStatus(status, ip, workflow) {
    const transitioning = TRANSITIONAL.has(status);
    const spinningUp    = isSpinningUp(status, workflow);

    // ── Badge ──
    let cls, label;
    if (status === 'running') {
      cls = 'running';     label = 'RUNNING';
    } else if (transitioning) {
      cls = 'staging';     label = status.toUpperCase();
    } else if (status === 'unknown') {
      // The panel couldn't read the VM. Don't claim OFFLINE and invite a Start.
      cls = 'staging';     label = 'UNKNOWN';
    } else if (spinningUp) {
      cls = 'spinning-up'; label = 'SPINNING UP';
    } else {
      cls = 'stopped';     label = 'OFFLINE';
    }
    badgeEl.className  = `badge ${cls}`;
    statusTxt.textContent = label;

    // ── Progress bar ──
    progressEl.classList.toggle('visible', transitioning || spinningUp);

    // ── IP ──
    if (ip) {
      ipEl.textContent = ip + ':25565';
      ipEl.classList.remove('pending');
    } else if (status === 'stopped' && !spinningUp) {
      ipEl.textContent = '—';
      ipEl.classList.remove('pending');
    } else {
      ipEl.textContent = 'Waiting for IP…';
      ipEl.classList.add('pending');
    }

    // ── Popup: show when MC server just became ready ──
    if (status === 'running' && prevStatus !== 'running') {
      showMcReadyPopup(ip);
    }
    prevStatus = status;

    // ── Buttons ──
    startBtn.disabled = (status === 'running' || status === 'unknown' || spinningUp);

  }

  function poll() {
    fetch('/api/status?world=' + currentWorld, { credentials: 'same-origin' })
      .then(r => { if (!r.ok) return null; return r.json(); })
      .then(data => {
        if (!data) return;
        applyStatus(data.status, data.ip, data.workflow);
        if (needsPolling(data.status, data.ip, data.workflow)) scheduleNext();
        else stopPolling();
      })
      .catch(() => scheduleNext());
  }

  function scheduleNext() { clearTimeout(timer); timer = setTimeout(poll, POLL_MS); }
  function stopPolling()  { clearTimeout(timer); timer = null; }

  // Switching reloads rather than swapping client-side: status, IP, progress
  // bar and popups are all rendered per world, and carrying one world's
  // in-flight state onto another shows the wrong thing. The reload is only
  // usable because ?world= opens straight into the panel (see enterPanel
  // call below), which is what previously bounced the user to the landing page.

  const worldSelect = document.getElementById('world-select');
  if (worldSelect) {
    worldSelect.addEventListener('change', function () {
      window.location.search = '?world=' + encodeURIComponent(this.value);
    });
  }

  // Kick off polling if needed
  const initStatus   = BOOT.status;
  const initIp       = BOOT.ip;
  const initWfStatus = BOOT.workflowStatus;
  const initWorkflow = initWfStatus ? { status: initWfStatus } : null;
  if (needsPolling(initStatus, initIp, initWorkflow)) scheduleNext();

  // Handle "Yes, start it!" — show spinning-up popup immediately, then poll
  const startForm = document.getElementById('start-form');
  if (startForm) {
    startForm.onsubmit = function(e) {
      e.preventDefault();
      dismissConfirmPopup();
      showPopup();

      applyStatus('stopped', '', { status: 'queued' });
      if (!timer) scheduleNext();

      // A failed dispatch used to be swallowed, leaving the UI "spinning up"
      // for a start that was never requested.
      fetch('/action/' + currentWorld + '/start', { method: 'POST', credentials: 'same-origin' })
        .then(r => { if (!r.ok) throw new Error('HTTP ' + r.status); })
        .catch(err => {
          console.error('Error triggering start action:', err);
          dismissPopup();
          applyStatus('stopped', '', null);
          alert('Could not start the server. Please try again in a minute.');
        });
    };
  }
})();
