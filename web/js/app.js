/* web/js/app.js – Frontend-Logik (reaktiv via WebSocket, komplett offline) */

const API = '';
let ws = null;
let currentState = null;
let players = [];
let config = {};
let calibMode = false;
let correctionThrowId = null;
let manualEntryMode = false;
let padSegment = 20;
let padMult = 1;
let firstHelloHandled = false;
let boardSize = 520;
const calibPoints = {};
const cameraSizes = {};
const lastFrameAt = {};
const orientationMode = {};
const quickMode = {};
const quickCenters = {};

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

async function api(path, options = {}) {
  const response = await fetch(API + path, {
    headers: { 'Content-Type': 'application/json' },
    ...options,
  });
  if (!response.ok) {
    let message = response.statusText;
    try { message = (await response.json()).detail || message; } catch (_) {}
    throw new Error(message);
  }
  if (response.status === 204) return null;
  return response.json();
}

function log(message, kind = 'info') {
  const box = $('#log');
  if (!box) return;
  const line = document.createElement('div');
  line.className = `log-line log-${kind}`;
  line.textContent = `[${new Date().toLocaleTimeString('de-DE')}] ${message}`;
  box.prepend(line);
  while (box.children.length > 40) box.lastChild.remove();
}

/* ------------------------------- WebSocket ------------------------------ */

function connectWS() {
  const protocol = location.protocol === 'https:' ? 'wss' : 'ws';
  ws = new WebSocket(`${protocol}://${location.host}/ws`);
  ws.onopen = () => {
    const dot = $('#ws-status');
    if (dot) dot.classList.add('online');
    const serverPill = $('#server-status-pill');
    if (serverPill) { serverPill.textContent = '● Lokalserver: läuft'; serverPill.classList.add('ok'); }
    log('WebSocket verbunden', 'ok');
  };
  ws.onclose = () => {
    const dot = $('#ws-status');
    if (dot) dot.classList.remove('online');
    const serverPill = $('#server-status-pill');
    if (serverPill) { serverPill.textContent = '● Lokalserver: getrennt'; serverPill.classList.remove('ok'); }
    log('WebSocket getrennt – versuche erneut …', 'warn');
    setTimeout(connectWS, 2000);
  };
  ws.onmessage = (event) => {
    const msg = JSON.parse(event.data);
    handleEvent(msg.event, msg.payload);
  };
}

function handleEvent(event, payload) {
  switch (event) {
    case 'hello':
      players = payload.players || [];
      config = payload.config || {};
      currentState = payload.state || null;
      renderPlayers(); renderState(); renderMatchSetup(); renderStatsPlayers(); renderConfig();
      updateCalibrationWarning(payload.detector?.calibrated || []);
      updateDetectorStatus(payload.detector?.debug?.awaiting_takeout ? 'TAKEOUT' : payload.detector?.state);
      if (!firstHelloHandled) {
        firstHelloHandled = true;
        if (payload.state?.match_id) {
          document.querySelector('[data-tab="game"]')?.click();
        }
      }
      break;
    case 'match_cancelled':
      currentState = payload.state || currentState;
      exitCorrectionPad();
      renderState();
      document.querySelector('[data-tab="dashboard"]')?.click();
      log('Match wurde abgebrochen', 'warn');
      break;
    case 'state':
    case 'match_started':
    case 'turn_end_manual':
      currentState = payload.state || payload;
      renderState();
      break;
    case 'throw':
      log(`${payload.player_name}: ${payload.throw?.label} (${payload.throw?.score})` +
          (payload.messages?.length ? ` – ${payload.messages.join(', ')}` : ''),
          payload.busted ? 'warn' : 'ok');
      const messages = payload.messages || [];
      if (payload.busted || messages.includes('bust')) showCallout('BUST!', 'red');
      else if (messages.includes('game_shot')) showCallout('AUS!', 'green');
      else if (messages.includes('180')) showCallout('180!', 'gold');
      else if (payload.throw?.label === 'BULL') showCallout('BULLSEYE!', 'red');
      currentState = payload.state || currentState;
      renderState();
      break;
    case 'frame': {
      const url = 'data:image/jpeg;base64,' + payload.data;
      $$(`img[data-camera="${payload.camera_id}"]`).forEach((img) => { img.src = url; });
      lastFrameAt[payload.camera_id] = Date.now();
      break;
    }
    case 'players_changed':
      players = payload.players || players;
      renderPlayers(); renderMatchSetup(); renderStatsPlayers();
      break;
    case 'hand_at_board':
      log('Hand am Board erkannt – bitte Darts entnehmen (offene Darts zählen als Miss)', 'warn');
      break;
    case 'hand_takeout_cancelled':
      log('Hand weg, Darts stecken noch – Aufnahme geht weiter', 'info');
      break;
    case 'speak':
      speak(payload);
      break;
    case 'calibration_points':
      calibPoints[payload.camera_id] = payload.points;
      renderCalibrationPoints(payload.camera_id, payload.points);
      break;
    case 'auto_calibration_done':
      if (payload.calibrated?.length) {
        log(`Auto-Kalibrierung abgeschlossen: ${payload.calibrated.join(', ')}`, 'ok');
      }
      updateCalibrationWarning(payload.calibrated || []);
      Object.entries(payload.results || {}).forEach(([cid, entry]) => {
        if (entry.points) renderCalibrationPoints(cid, entry.points);
      });
      break;
    case 'server_ready':
      updateCalibrationWarning(payload.detector?.calibrated || []);
      break;
    case 'motion_started':
      updateDetectorStatus('TRACKING');
      break;
    case 'dart_stuck':
      updateDetectorStatus(payload?.awaiting_takeout ? 'TAKEOUT' : 'STUCK');
      break;
    case 'turn_end':
      updateDetectorStatus('TAKEOUT');
      break;
    case 'darts_removed':
      updateDetectorStatus('IDLE');
      log('Darts entnommen – bereit für die nächste Aufnahme', 'info');
      break;
    case 'detector_idle':
      updateDetectorStatus('IDLE');
      break;
    case 'error':
      log(payload.message || 'Fehler', 'warn');
      break;
    default:
      if (event === 'game_shot' || event === 'match_end') log('Game Shot!', 'ok');
  }
}

function updateDetectorStatus(state) {
  const el = $('#detector-status');
  if (!el || !state) return;
  const labels = {
    IDLE: ['Bereit – Dart werfen', 'ok'],
    TRACKING: ['Dart erkannt – erwarte ruhige Lage …', 'warn'],
    STUCK: ['Dart gewertet – weiter werfen', 'info'],
    TAKEOUT: ['Runde beendet – bitte Darts entnehmen', 'info'],
  };
  const [text, cls] = labels[state] || [`Erkennung: ${state}`, 'muted'];
  el.textContent = text;
  el.className = `detector-status ${cls}`;
  const pill = $('#camera-status-pill');
  if (pill) {
    const pillLabels = {
      IDLE: 'VERBUNDEN',
      TRACKING: 'ERKENNT DART',
      STUCK: 'WURF ERKANNT',
      TAKEOUT: 'TAKEOUT',
    };
    pill.textContent = `KAMERA: ${pillLabels[state] || state}`;
    pill.className = `status-pill ${cls}`;
  }
}

let calloutTimer = null;

function showCallout(text, kindClass) {
  const badge = $('#callout-badge');
  const label = $('#callout-text');
  if (!badge || !label) return;
  label.textContent = text;
  badge.className = `callout-badge show ${kindClass}`;
  clearTimeout(calloutTimer);
  calloutTimer = setTimeout(() => badge.classList.remove('show'), 2600);
}

function speak(payload) {
  // Keine Browser-Sprachausgabe mehr: Der Server spielt alle Ansagen lokal
  // ab (Voice-Pack). Frueher sprachen Server *und* Browser -> jede Ansage doppelt.
  void payload;
}

/* --------------------------------- Tabs --------------------------------- */

function initTabs() {
  $$('.tab-button').forEach((button) => {
    button.addEventListener('click', () => {
      $$('.tab-button').forEach((b) => b.classList.remove('active'));
      $$('.tab-panel').forEach((p) => p.classList.add('hidden'));
      button.classList.add('active');
      $('#tab-' + button.dataset.tab).classList.remove('hidden');
      if (button.dataset.tab === 'stats') loadStats();
      if (button.dataset.tab === 'calibration') ensureCalibrationUI();
    });
  });
}

/* ------------------------------ Live-Ansicht ---------------------------- */

function initBoard() {
  const container = $('#board-container');
  container.innerHTML = DartBoard.boardSVG(boardSize);
  const svg = container.querySelector('svg');
  svg.addEventListener('click', (evt) => {
    const point = DartBoard.boardPointFromEvent(evt, svg, boardSize);
    if (calibMode || correctionThrowId !== null) return;
    if (!currentState || !currentState.match_id) {
      log('Kein aktives Match – bitte zuerst Spiel starten', 'warn');
      return;
    }
    manualThrow(point.segment, point.multiplier, point.x, point.y);
  });
}

async function manualThrow(segment, multiplier, x = 0, y = 0) {
  try {
    const state = await api('/api/throw/manual', {
      method: 'POST',
      body: JSON.stringify({ segment, multiplier, x, y }),
    });
    currentState = state;
    renderState();
    return true;
  } catch (err) { log(err.message, 'warn'); return false; }
}

function renderState() {
  const state = currentState;
  if (!state) return;
  const matchWarning = $('#match-warning');
  if (matchWarning) matchWarning.classList.toggle('hidden', Boolean(state.match_id));

  renderMatchInfo(state);

  const playersBox = $('#scoreboard');
  if (!state.players?.length) {
    playersBox.innerHTML = '<p class="muted">Noch kein Match gestartet. Wähle oben Modus und Spieler.</p>';
    return;
  }
  playersBox.innerHTML = state.players.map((p) => {
    const active = p.id === state.active_player_id;
    const pThrows = (state.throws || []).filter((t) => t.player_id === p.id);
    const avg3 = pThrows.length
      ? ((pThrows.reduce((s, t) => s + t.score, 0) / pThrows.length) * 3).toFixed(1).replace('.', ',')
      : '–';
    let value = '';
    if (state.mode === 'x01') value = state.remaining?.[p.id] ?? state.start_score;
    else if (state.mode === 'cricket' || state.mode === 'tactics') value = state.points?.[p.id] ?? 0;
    else if (state.progress) value = state.progress[p.id] ?? 0;
    else if (state.total) value = state.total[p.id] ?? 0;
    else if (state.value) value = state.value[p.id] ?? 0;
    else if (state.life) value = `${state.life[p.id]} ❤`;
    return `<div class="player-card ${active ? 'active' : ''}" style="--player-color:${playerColor(p.id)}">
      <div class="player-name">${escapeHTML(p.name)}</div>
      <div class="player-score">${value}</div>
      <div class="player-meta">Legs ${p.legs || 0} · Sets ${p.sets || 0} · Ø ${avg3} · ${pThrows.length} Darts</div>
    </div>`;
  }).join('');

  $('#round-info').textContent = `Aufnahme ${state.round_no || 1} · Dart ${state.dart_no || 1}/3`;
  $('#turn-total').textContent = `Aufnahme: ${state.turn_total || 0} Punkte`;
  $('#checkout').textContent = state.checkout?.length
    ? 'Checkout: ' + state.checkout.slice(0, 3).join('  |  ')
    : '';

  const svg = $('#board-container svg');
  if (svg) {
    if (correctionThrowId !== null) {
      DartBoard.drawDarts(svg, state.throws || [], boardSize);
    } else {
      DartBoard.drawDarts(svg, (state.throws || []).filter((t) => t.round_no === state.round_no), boardSize);
    }
  }
  renderThrowList(state);
  renderTimeline(state);
  renderMatchTitle(state);
  $('#bot-stats').textContent = state.bot?.darts
    ? `Bot: ${state.bot.average} Average (Ziel ${state.bot.target})`
    : '';
  const cancelBtn = $('#btn-cancel-match');
  if (cancelBtn) cancelBtn.disabled = !state?.match_id;
}

function dartPip(filled) {
  return `<svg class="dart-pip ${filled ? 'filled' : ''}" viewBox="0 0 24 24" aria-hidden="true">
    <path d="M4 20 L15 9" stroke="currentColor" stroke-width="2" fill="none"/>
    <path d="M9 15 L13 11" stroke="currentColor" stroke-width="4" fill="none"/>
    <polygon points="15,9 21,3 21,9 16,12" fill="currentColor"/>
  </svg>`;
}

function renderTimeline(state) {
  const box = $('#match-timeline');
  if (!box) return;
  const throws = state.throws || [];
  if (!throws.length) {
    box.innerHTML = '<p class="muted">Noch keine Aufnahme gespielt.</p>';
    return;
  }
  const rounds = {};
  throws.forEach((t) => {
    rounds[t.round_no] = rounds[t.round_no] || {};
    rounds[t.round_no][t.player_id] = (rounds[t.round_no][t.player_id] || 0) + t.score;
  });
  const playerIds = [...new Set(throws.map((t) => t.player_id))];
  box.innerHTML = Object.keys(rounds)
    .sort((a, b) => Number(a) - Number(b))
    .map((r) => `
      <div class="timeline-round">
        <span class="timeline-label">R${r}</span>
        ${playerIds.map((pid) => `<span class="timeline-chip ${pid === state.active_player_id ? 'active' : ''}" style="--player-color:${playerColor(pid)}" title="${escapeHTML(playerName(pid))}">${rounds[r][pid] ?? 0}</span>`).join('')}
      </div>`).join('');
}

function renderMatchTitle(state) {
  const bar = $('#match-title-bar');
  if (!bar) return;
  if (!state?.match_id) {
    bar.textContent = 'Kein aktives Match';
    return;
  }
  const mode = MODE_SETTINGS[state.mode] || { label: state.mode || 'Match' };
  const legs = state.legs || 1;
  bar.textContent = `${mode.label}${state.start_score ? ' ' + state.start_score : ''} · Best of ${legs} Leg${legs > 1 ? 's' : ''} · Set ${state.set_index || 1} · Leg ${state.leg_index || 1} · ${playerName(state.active_player_id)}`;
}

function renderMatchInfo(state) {
  const box = $('#match-info');
  if (!box) return;
  if (!state.match_id) {
    box.innerHTML = '<span class="muted">Kein Match aktiv.</span>';
    return;
  }
  const mode = MODE_SETTINGS[state.mode] || { label: state.mode || 'Match' };
  const names = (state.players || []).map((p) => escapeHTML(p.name)).join(' · ');
  const leg = state.leg_index ?? 1;
  const set = state.set_index ?? 1;
  const extra = state.start_score ? ` · ${state.start_score}` : '';
  const thrown = state.finished ? 3 : Math.min(3, Math.max(0, (state.dart_no || 1) - 1));
  const pips = [0, 1, 2].map((i) => dartPip(i < thrown)).join('');
  box.innerHTML = `
    <div class="match-info-mode">${escapeHTML(mode.label)}${extra}</div>
    <div class="match-info-players">${names || '—'}</div>
    <div class="match-info-meta">Leg ${leg} · Set ${set} · Aufnahme ${state.round_no || 1}</div>
    <div class="dart-pips" style="--pip:${playerColor(state.active_player_id)}">${pips}</div>`;
}

function renderThrowList(state) {
  const list = $('#throw-list');
  if (!list) return;
  const throws = state.throws || [];
  list.innerHTML = throws.length ? throws.map((t) => `
    <button class="throw-row ${t.busted ? 'busted' : ''} ${t.id === correctionThrowId ? 'selected' : ''}"
            data-id="${t.id}" title="Zum Korrigieren anklicken">
      <span>R${t.round_no} D${t.dart_no}</span>
      <strong>${escapeHTML(t.label)}</strong>
      <span>${t.score}</span>
      <span class="muted">${escapeHTML(playerName(t.player_id))}</span>
    </button>`).join('') : '<p class="muted">Noch keine Würfe.</p>';
  list.querySelectorAll('.throw-row').forEach((row) => {
    row.addEventListener('click', () => enterCorrection(Number(row.dataset.id)));
  });
}

function playerColor(id) {
  const p = players.find((p) => p.id === id);
  return p?.color || '#4dd2ff';
}
function playerName(id) {
  const p = players.find((p) => p.id === id);
  return p?.name || String(id);
}
function escapeHTML(text) {
  return String(text).replace(/[&<>"']/g, (c) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

function initLiveControls() {
  $('#btn-resume-match')?.addEventListener('click', async () => {
    try {
      currentState = await api('/api/match/resume', { method: 'POST', body: '{}' });
      renderState();
      document.querySelector('[data-tab="game"]')?.click();
      log('Letztes Match fortgesetzt', 'ok');
    } catch (err) {
      log(`Match konnte nicht fortgesetzt werden: ${err.message || err}`, 'error');
    }
  });
  $('#btn-cancel-match')?.addEventListener('click', async () => {
    if (!currentState?.match_id) return;
    if (!confirm('Aktuelles Match wirklich abbrechen? Die Partie wird ohne Sieger verworfen (Würfe bleiben in der Historie).')) return;
    try {
      currentState = await api('/api/match/cancel', { method: 'POST' });
      exitCorrectionPad();
      renderState();
      document.querySelector('[data-tab="dashboard"]')?.click();
      log('Match abgebrochen', 'warn');
    } catch (err) {
      log(`Match konnte nicht abgebrochen werden: ${err.message || err}`, 'error');
    }
  });
  $('#btn-undo').addEventListener('click', async () => {
    currentState = await api('/api/throw/undo', { method: 'POST' }); renderState();
  });
  $('#btn-next-turn').addEventListener('click', async () => {
    currentState = await api('/api/turn/next', { method: 'POST' }); renderState();
  });
  $('#btn-next-leg').addEventListener('click', async () => {
    currentState = await api('/api/leg/next', { method: 'POST' }); renderState();
  });
  $('#btn-bot').addEventListener('click', async () => {
    currentState = await api('/api/bot/throw', { method: 'POST' }); renderState();
  });
  $('#btn-clear-correction').addEventListener('click', () => {
    exitCorrectionPad(); renderState();
  });
  $('#bot-average').addEventListener('change', async (evt) => {
    await api('/api/bot/settings', {
      method: 'POST', body: JSON.stringify({ target_average: Number(evt.target.value) })
    });
    log('Bot-Ziel aktualisiert', 'ok');
  });

  $$('.quick-throw').forEach((button) => {
    button.addEventListener('click', () => {
      const [segment, multiplier] = button.dataset.value.split(':').map(Number);
      manualThrow(segment, multiplier);
    });
  });

  $('#toggle-cameras').addEventListener('click', (evt) => {
    const box = $('#camera-strip');
    const visible = box.classList.toggle('hidden') === false;
    evt.currentTarget.textContent = visible ? 'Kameras ausblenden' : 'Kameras';
  });
}

/* ------------------------------ Korrektur ------------------------------- */

function padLabel() {
  if (padSegment === 0) return 'MISS';
  if (padSegment === 25) return padMult === 2 ? 'BULL' : '25';
  return `${{1: 'S', 2: 'D', 3: 'T'}[padMult]}${padSegment}`;
}

function updatePadSelection() {
  $$('.pad-mult').forEach((b) => b.classList.toggle('active', Number(b.dataset.mult) === padMult));
  $$('.pad-num').forEach((b) => b.classList.toggle('active', Number(b.dataset.num) === padSegment));
  $('#pad-bull')?.classList.toggle('active', padSegment === 25 && padMult === 2);
  $('#pad-25')?.classList.toggle('active', padSegment === 25 && padMult === 1);
  $('#pad-miss')?.classList.toggle('active', padSegment === 0);
  const title = $('#correction-pad-title');
  if (title) {
    const prefix = manualEntryMode
      ? `Neuen Wurf eintragen (${playerName(currentState?.active_player_id || '') || '–'})`
      : `Wurf #${correctionThrowId} korrigieren`;
    title.textContent = `${prefix} – Auswahl: ${padLabel()}`;
  }
}

function showCorrectionPad() {
  $('#correction-pad')?.classList.remove('hidden');
  updatePadSelection();
}

function exitCorrectionPad() {
  correctionThrowId = null;
  manualEntryMode = false;
  $('#correction-pad')?.classList.add('hidden');
  $('#btn-clear-correction')?.classList.add('hidden');
  const info = $('#correction-info');
  if (info) info.textContent = '';
}

function enterCorrection(throwId) {
  const t = (currentState?.throws || []).find((x) => x.id === throwId);
  correctionThrowId = throwId;
  manualEntryMode = false;
  if (t) {
    padSegment = t.segment ?? 20;
    padMult = t.multiplier || 1;
  }
  showCorrectionPad();
  $('#btn-clear-correction')?.classList.remove('hidden');
  const info = $('#correction-info');
  if (info) {
    info.textContent = `Korrektur für Wurf #${throwId} (${t?.label || ''}): Segment unten wählen oder auf dem Board antippen.`;
  }
  renderState();
}

function initCorrection() {
  const svg = $('#board-container svg');
  svg.addEventListener('click', async (evt) => {
    if (correctionThrowId === null) return;
    const point = DartBoard.boardPointFromEvent(evt, svg, boardSize);
    try {
      currentState = await api('/api/throw/correct', {
        method: 'POST',
        body: JSON.stringify({
          throw_id: correctionThrowId,
          segment: point.segment,
          multiplier: point.multiplier,
        }),
      });
      log(`Wurf #${correctionThrowId} korrigiert zu ${point.label}`, 'ok');
      exitCorrectionPad();
      renderState();
    } catch (err) { log(err.message, 'warn'); }
  });

  // Segment-Pad fuer Korrektur/Eintrag ohne SVG-Klick.
  const padNumbers = $('#pad-numbers');
  if (padNumbers) {
    padNumbers.innerHTML = Array.from(
      { length: 20 },
      (_, i) => `<button class="pad-num" data-num="${i + 1}">${i + 1}</button>`
    ).join('');
    padNumbers.querySelectorAll('.pad-num').forEach((b) => b.addEventListener('click', () => {
      padSegment = Number(b.dataset.num);
      updatePadSelection();
    }));
  }
  $$('.pad-mult').forEach((b) => b.addEventListener('click', () => {
    const m = Number(b.dataset.mult);
    if (padSegment === 25 && m === 3) return;
    padMult = m;
    updatePadSelection();
  }));
  $('#pad-bull')?.addEventListener('click', () => { padSegment = 25; padMult = 2; updatePadSelection(); });
  $('#pad-25')?.addEventListener('click', () => { padSegment = 25; padMult = 1; updatePadSelection(); });
  $('#pad-miss')?.addEventListener('click', () => { padSegment = 0; updatePadSelection(); });
  $('#pad-cancel')?.addEventListener('click', () => { exitCorrectionPad(); renderState(); });
  $('#pad-apply')?.addEventListener('click', async () => {
    try {
      const multiplier = padSegment === 0 ? 0 : padMult;
      if (correctionThrowId !== null) {
        currentState = await api('/api/throw/correct', {
          method: 'POST',
          body: JSON.stringify({ throw_id: correctionThrowId, segment: padSegment, multiplier }),
        });
        log(`Wurf #${correctionThrowId} korrigiert zu ${padLabel()}`, 'ok');
      } else if (manualEntryMode) {
        const ok = await manualThrow(padSegment, multiplier);
        if (!ok) return;
        log(`Wurf manuell eingetragen: ${padLabel()}`, 'ok');
      }
      exitCorrectionPad();
      renderState();
    } catch (err) { log(err.message, 'warn'); }
  });
  $('#btn-manual-entry')?.addEventListener('click', () => {
    correctionThrowId = null;
    manualEntryMode = true;
    padSegment = 20;
    padMult = 1;
    showCorrectionPad();
  });
}

/* --------------------------- Spieler & Match ---------------------------- */

function renderPlayers() {
  const box = $('#player-list');
  if (!box) return;
  box.innerHTML = players.length ? players.map((p) => `
    <div class="list-row">
      <span class="dot" style="background:${escapeHTML(p.color)}"></span>
      <span>${escapeHTML(p.name)}</span>
      <span class="muted">${new Date(p.created_at).toLocaleDateString('de-DE')}</span>
      <button class="danger small" data-delete="${p.id}">Löschen</button>
    </div>`).join('') : '<p class="muted">Keine Spieler angelegt.</p>';
  box.querySelectorAll('[data-delete]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      if (!confirm('Spieler wirklich löschen?')) return;
      await api('/api/players/' + btn.dataset.delete, { method: 'DELETE' });
      players = await api('/api/players'); renderPlayers(); renderMatchSetup();
    });
  });
}

function renderStatsPlayers() {
  const select = $('#stats-player');
  if (!select) return;
  const current = select.value;
  select.innerHTML = players.map((p) =>
    `<option value="${p.id}">${escapeHTML(p.name)}</option>`).join('');
  if (current && players.some((p) => String(p.id) === current)) select.value = current;
}

function initPlayerForm() {
  $('#player-form').addEventListener('submit', async (evt) => {
    evt.preventDefault();
    const name = $('#new-player-name').value.trim();
    if (!name) return;
    await api('/api/players', {
      method: 'POST',
      body: JSON.stringify({ name, color: $('#new-player-color').value }),
    });
    $('#new-player-name').value = '';
    players = await api('/api/players'); renderPlayers(); renderMatchSetup();
  });
}

let selectedPlayerIds = null;

function renderMatchSetup() {
  const select = $('#match-players');
  if (!select) return;
  if (selectedPlayerIds === null) {
    // Beim ersten Laden die ersten beiden Spieler vorauswählen.
    selectedPlayerIds = players.slice(0, 2).map((p) => p.id);
  }
  const valid = new Set(players.map((p) => p.id));
  selectedPlayerIds = selectedPlayerIds.filter((id) => valid.has(id));

  select.innerHTML = players.map((p) =>
    `<option value="${p.id}" ${selectedPlayerIds.includes(p.id) ? 'selected' : ''}>${escapeHTML(p.name)}</option>`
  ).join('');
  renderPlayerPicker();
  updateSetupHint();
}

function renderPlayerPicker() {
  const box = $('#player-picker');
  if (!box) return;
  if (!players.length) {
    box.innerHTML = '<p class="muted">Noch keine Spieler angelegt. Bitte im Tab „Spieler“ einen Spieler anlegen.</p>';
    return;
  }
  box.innerHTML = players.map((p) => {
    const active = selectedPlayerIds.includes(p.id);
    return `<button type="button" class="player-choice ${active ? 'active' : ''}"
      data-player-id="${p.id}" style="--player-color:${escapeHTML(p.color || '#4dd2ff')}">
      <span class="dot" style="background:${escapeHTML(p.color || '#4dd2ff')}"></span>
      <span class="player-choice-name">${escapeHTML(p.name)}</span>
      <span class="player-choice-check">${active ? '✓' : '+'}</span>
    </button>`;
  }).join('');
}

function updateSetupHint() {
  const hint = $('#match-setup-hint');
  if (!hint) return;
  const mode = MODE_SETTINGS[$('#match-mode')?.value];
  const count = selectedPlayerIds?.length || 0;
  if (!count) {
    hint.textContent = 'Bitte mindestens einen Spieler markieren.';
    return;
  }
  hint.textContent = `${count} Spieler · ${mode?.label || 'Modus'}`;
}

function chooseMode(key) {
  const modeSelect = $('#match-mode');
  if (!modeSelect) return;
  modeSelect.value = key;
  renderModeCards();
  renderModeSettings();
  updateSetupHint();
}

function renderModeCards() {
  const box = $('#mode-cards');
  if (!box) return;
  const current = $('#match-mode')?.value;
  box.innerHTML = Object.entries(MODE_SETTINGS).map(([key, m]) => `
    <button type="button" class="mode-card ${key === current ? 'active' : ''}" data-mode="${key}">
      <span class="mode-name">${escapeHTML(m.label)}</span>
      <span class="mode-tag">${escapeHTML(m.tag)}</span>
      <span class="mode-desc">${escapeHTML(m.desc)}</span>
    </button>`).join('');
  const help = $('#mode-help');
  if (help) {
    const m = MODE_SETTINGS[current];
    help.textContent = m ? `${m.label}: ${m.desc}` : '';
  }
}

function setSetupCollapsed(collapsed) {
  const panel = $('#match-setup-panel');
  const button = $('#btn-toggle-setup');
  if (!panel) return;
  panel.classList.toggle('collapsed', collapsed);
  if (button) button.textContent = collapsed ? 'Öffnen' : 'Einklappen';
}

function initMatchSetup() {
  const modeSelect = $('#match-mode');
  Object.keys(MODE_SETTINGS).forEach((key) => {
    const option = document.createElement('option');
    option.value = key; option.textContent = MODE_SETTINGS[key].label;
    modeSelect.appendChild(option);
  });
  modeSelect.value = 'x01';
  renderModeCards();
  renderModeSettings();

  $('#mode-cards').addEventListener('click', (evt) => {
    const card = evt.target.closest('[data-mode]');
    if (card) chooseMode(card.dataset.mode);
  });
  $('#player-picker').addEventListener('click', (evt) => {
    const choice = evt.target.closest('[data-player-id]');
    if (!choice) return;
    const id = Number(choice.dataset.playerId);
    if (selectedPlayerIds.includes(id)) {
      selectedPlayerIds = selectedPlayerIds.filter((pid) => pid !== id);
    } else {
      selectedPlayerIds = [...selectedPlayerIds, id];
    }
    renderMatchSetup();
  });

  $('#btn-toggle-setup').addEventListener('click', () => {
    const panel = $('#match-setup-panel');
    setSetupCollapsed(!panel.classList.contains('collapsed'));
  });
  $('#btn-focus-setup').addEventListener('click', () => {
    setSetupCollapsed(false);
    document.querySelector('[data-tab="dashboard"]')?.click();
  });

  $('#match-form').addEventListener('submit', async (evt) => {
    evt.preventDefault();
    const ids = selectedPlayerIds.slice();
    if (!ids.length) { log('Bitte mindestens einen Spieler auswählen', 'warn'); return; }
    const settings = collectModeSettings();
    try {
      currentState = await api('/api/match/start', {
        method: 'POST',
        body: JSON.stringify({ mode: modeSelect.value, players: ids, settings }),
      });
      log('Match gestartet', 'ok');
      renderState();
      setSetupCollapsed(true);
      document.querySelector('[data-tab="game"]')?.click();
    } catch (err) { log(err.message, 'warn'); }
  });
}

const MODE_SETTINGS = {
  x01: {
    label: 'X01', tag: '501 · Doppel-Out',
    desc: 'Klassisch von der Startzahl auf 0 herunterspielen. Das Leg endet mit einem Doppel.',
  },
  cricket: {
    label: 'Cricket', tag: '15–20 + Bull',
    desc: 'Felder 15 bis 20 und Bull dreimal abdecken und dabei Punkte sammeln.',
  },
  tactics: {
    label: 'Tactics', tag: 'Cricket-Variante',
    desc: 'Cricket mit taktischen Regeln – Cut-Throat oder No-Score.',
  },
  around_the_clock: {
    label: 'Around the Clock', tag: '1 → 20 → Bull',
    desc: 'Der Reihe nach alle Zahlen von 1 bis 20 und zum Schluss Bull treffen.',
  },
  shanghai: {
    label: 'Shanghai', tag: '1 Runde pro Zahl',
    desc: 'Pro Runde eine Zahl – Single, Double und Triple sammeln.',
  },
  count_up: {
    label: 'Count-Up', tag: 'Punkte sammeln',
    desc: 'In einer festen Anzahl Runden so viele Punkte wie möglich werfen.',
  },
  bobs_27: {
    label: "Bob's 27", tag: 'Doppel-Training',
    desc: 'Start mit 27 Punkten. Nur Doppel bringen Punkte, Fehlwürfe setzen zurück.',
  },
  killer: {
    label: 'Killer', tag: 'Duell mit Leben',
    desc: 'Gegner ausschalten und dabei die eigenen Leben verteidigen.',
  },
};

function renderModeSettings() {
  const mode = $('#match-mode').value;
  const box = $('#mode-settings');
  if (mode === 'x01') {
    box.innerHTML = `
      <label>Start <select id="cfg-start"><option>121</option><option>170</option><option>301</option><option selected>501</option><option>701</option><option>901</option></select></label>
      <label>In <select id="cfg-in"><option value="straight">Straight</option><option value="double">Double</option><option value="master">Master</option></select></label>
      <label>Out <select id="cfg-out"><option value="straight">Straight</option><option value="double" selected>Double</option><option value="master">Master</option></select></label>
      <label>Legs <input id="cfg-legs" type="number" value="1" min="1"></label>
      <label>Sets <input id="cfg-sets" type="number" value="1" min="1"></label>`;
  } else if (mode === 'cricket' || mode === 'tactics') {
    box.innerHTML = `<label>Stil <select id="cfg-style"><option value="standard">Standard</option><option value="cut_throat">Cut-Throat</option><option value="no_score">No-Score</option></select></label>`;
  } else if (mode === 'around_the_clock') {
    box.innerHTML = `<label>Modus <select id="cfg-multiplier"><option value="1">Singles</option><option value="2">Doubles</option><option value="3">Triples</option></select></label>`;
  } else if (mode === 'count_up') {
    box.innerHTML = `<label>Runden <input id="cfg-rounds" type="number" value="8" min="1"></label>`;
  } else if (mode === 'killer') {
    box.innerHTML = `<label>Leben <input id="cfg-lives" type="number" value="3" min="1"></label>`;
  } else {
    box.innerHTML = '<p class="muted small">Für diesen Modus sind keine weiteren Einstellungen nötig.</p>';
  }
}

function collectModeSettings() {
  const value = (id) => document.getElementById(id)?.value;
  const mode = $('#match-mode').value;
  if (mode === 'x01') return {
    start_score: Number(value('cfg-start')), in_mode: value('cfg-in'),
    out_mode: value('cfg-out'), legs: Number(value('cfg-legs')), sets: Number(value('cfg-sets')),
  };
  if (mode === 'cricket' || mode === 'tactics') return { style: value('cfg-style') };
  if (mode === 'around_the_clock') return { multiplier: Number(value('cfg-multiplier')) };
  if (mode === 'count_up') return { rounds: Number(value('cfg-rounds')) };
  if (mode === 'killer') return { lives: Number(value('cfg-lives')) };
  return {};
}

/* ------------------------------ Kalibrierung ---------------------------- */

function ensureCalibrationUI() {
  if ($('#calib-cameras').children.length) { loadDetectorDebug(); return; }
  const cameras = ['cam_top', 'cam_left', 'cam_right'];
  $('#calib-cameras').innerHTML = cameras.map((id) => `
    <div class="cam-card">
      <h3>${id}</h3>
      <div class="cam-frame">
        <img data-camera="${id}" alt="${id}" src="/api/frame/${id}.jpg">
        <svg viewBox="0 0 480 270" class="calib-overlay" data-overlay="${id}"></svg>
      </div>
      <div class="button-row">
        <button data-calib-quick="${id}" class="primary">Schnell (frontal)</button>
        <button data-calib-orientation="${id}">20-Feld setzen</button>
        <button data-calib-auto="${id}">Auto</button>
        <button data-calib-clear="${id}">Punkte leeren</button>
        <button data-calib-apply="${id}">Homografie berechnen</button>
      </div>
      <div class="calib-points" data-points="${id}"></div>
    </div>`).join('');
  $$('[data-calib-clear]').forEach((btn) => btn.addEventListener('click', async () => {
    await api(`/api/calibration/${btn.dataset.calibClear}/clear`, { method: 'POST' });
  }));
  $$('[data-calib-apply]').forEach((btn) => btn.addEventListener('click', () => applyCalibration(btn.dataset.calibApply)));
  $$('[data-calib-auto]').forEach((btn) => btn.addEventListener('click', () => autoCalibrate(btn.dataset.calibAuto)));
  $$('[data-calib-quick]').forEach((btn) => btn.addEventListener('click', () => {
    const id = btn.dataset.calibQuick;
    quickMode[id] = 'bull';
    quickCenters[id] = null;
    btn.classList.add('active');
    const label = $(`[data-points="${id}"]`);
    if (label) label.textContent = '1/2: Bitte auf die Mitte des BULL klicken …';
    log(`${id}: Schnellkalibrierung – zuerst die Bullmitte anklicken`, 'info');
  }));
  $$('[data-calib-orientation]').forEach((btn) => btn.addEventListener('click', () => {
    const id = btn.dataset.calibOrientation;
    orientationMode[id] = !orientationMode[id];
    btn.classList.toggle('active', !!orientationMode[id]);
    const label = $(`[data-points="${id}"]`);
    if (label && orientationMode[id]) label.textContent = 'Bitte auf das 20-Feld im Bild klicken …';
  }));
  $$('[data-overlay]').forEach((svg) => {
    svg.addEventListener('click', async (evt) => {
      const rect = svg.getBoundingClientRect();
      const cameraId = svg.dataset.overlay;
      const natural = cameraSizes[cameraId] || { w: 1280, h: 720 };
      const overlayX = (evt.clientX - rect.left) * 480 / rect.width;
      const overlayY = (evt.clientY - rect.top) * 270 / rect.height;
      // Overlay-Klick (480x270) in native Kamerakoordinaten übersetzen.
      const x = overlayX * natural.w / 480;
      const y = overlayY * natural.h / 270;
      if (quickMode[cameraId]) {
        const point = [Number(x.toFixed(1)), Number(y.toFixed(1))];
        if (quickMode[cameraId] === 'bull') {
          quickCenters[cameraId] = point;
          quickMode[cameraId] = 'outer';
          const label = $(`[data-points="${cameraId}"]`);
          if (label) label.textContent = '2/2: Bitte auf das 20-Feld klicken …';
          log(`${cameraId}: Bull bei (${point[0]}, ${point[1]}) – jetzt 20-Feld anklicken`, 'info');
        } else {
          const center = quickCenters[cameraId];
          quickMode[cameraId] = null;
          quickCenters[cameraId] = null;
          $(`[data-calib-quick="${cameraId}"]`)?.classList.remove('active');
          await quickCalibrate(cameraId, center, point);
        }
        return;
      }
      if (orientationMode[cameraId]) {
        orientationMode[cameraId] = false;
        $(`[data-calib-orientation="${cameraId}"]`)?.classList.remove('active');
        await autoCalibrate(cameraId, [Number(x.toFixed(1)), Number(y.toFixed(1))]);
        return;
      }
      try {
        // Die HTTP-Antwort direkt verwenden. Früher kamen die Punkte nur über
        // das WebSocket-Event - wenn das kurz unterbrochen war, schien die
        // Kalibrierung "nicht zu funktionieren".
        const result = await api(`/api/calibration/${cameraId}/point`, {
          method: 'POST', body: JSON.stringify([Number(x.toFixed(1)), Number(y.toFixed(1))]),
        });
        calibPoints[cameraId] = result.points;
        renderCalibrationPoints(cameraId, result.points);
        if (result.points.length === 4) {
          log(`${cameraId}: 4 Punkte erfasst – Homografie wird berechnet`, 'ok');
          await applyCalibration(cameraId);
        }
      } catch (err) { log(err.message, 'warn'); }
    });
  });
  api('/api/detector/status').then((status) => {
    Object.entries(status.cameras || {}).forEach(([id, cam]) => {
      cameraSizes[id] = { w: cam.width || 1280, h: cam.height || 720 };
    });
    loadDetectorDebug();
  }).catch(() => loadDetectorDebug());
}

const CALIB_TARGETS = ['20-Doppel (oben)', '6-Doppel (rechts)', '3-Doppel (unten)', '11-Doppel (links)'];

function renderCalibrationPoints(cameraId, points) {
  const svg = $(`[data-overlay="${cameraId}"]`);
  if (!svg) return;
  const natural = cameraSizes[cameraId] || { w: 1280, h: 720 };
  svg.innerHTML = points.map((p, i) => {
    const x = p[0] * 480 / natural.w;
    const y = p[1] * 270 / natural.h;
    return `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="7" fill="none" stroke="#00e5ff" stroke-width="2"/>
     <text x="${(x + 9).toFixed(1)}" y="${(y - 8).toFixed(1)}" fill="#00e5ff" font-size="12">${i + 1}</text>`;
  }).join('');
  const label = $(`[data-points="${cameraId}"]`);
  if (label) {
    label.textContent = points.length >= 4
      ? '4/4 – Homografie wird berechnet …'
      : `${points.length}/4 – jetzt ${CALIB_TARGETS[points.length]} anklicken`;
  }
}

async function applyCalibration(cameraId) {
  const stored = calibPoints[cameraId] || [];
  if (stored.length < 4) { log('Bitte 4 Punkte anklicken', 'warn'); return; }
  try {
    await api(`/api/calibration/${cameraId}`, {
      method: 'POST',
      body: JSON.stringify({ points: stored, name: cameraId }),
    });
    log(`${cameraId} kalibriert (${stored.length} Punkte)`, 'ok');
    const status = await api('/api/detector/status');
    updateCalibrationWarning(status.calibrated || []);
    loadDetectorDebug();
  } catch (err) { log(err.message, 'warn'); }
}

async function quickCalibrate(cameraId, center, outer) {
  try {
    const result = await api(`/api/calibration/${cameraId}/quick`, {
      method: 'POST', body: JSON.stringify({ center, outer }),
    });
    calibPoints[cameraId] = result.points || [];
    renderCalibrationPoints(cameraId, calibPoints[cameraId]);
    log(`${cameraId} kalibriert: Radius ${result.radius} px, Drehung ${result.angle_deg}°`, 'ok');
    const status = await api('/api/detector/status');
    updateCalibrationWarning(status.calibrated || []);
    loadDetectorDebug();
  } catch (err) { log(err.message, 'warn'); }
}

async function autoCalibrate(cameraId, orientation = null) {
  try {
    const body = orientation ? { orientation } : {};
    const result = await api(`/api/calibration/${cameraId}/auto`, {
      method: 'POST', body: JSON.stringify(body),
    });
    calibPoints[cameraId] = result.points || [];
    renderCalibrationPoints(cameraId, calibPoints[cameraId]);
    const det = result.detection || {};
    log(`${cameraId} automatisch kalibriert: Zentrum ${JSON.stringify(det.center)}, ` +
        `Radius ${det.radius}, confidence ${det.confidence}`, 'ok');
    const status = await api('/api/detector/status');
    updateCalibrationWarning(status.calibrated || []);
    loadDetectorDebug();
  } catch (err) { log(err.message, 'warn'); }
}

async function autoCalibrateAll() {
  const btn = $('#btn-auto-calibrate');
  if (btn) { btn.disabled = true; btn.textContent = 'Kalibriere …'; }
  try {
    const result = await api('/api/calibration/auto/all', {
      method: 'POST', body: JSON.stringify({ only_missing: false }),
    });
    Object.entries(result.results || {}).forEach(([id, entry]) => {
      if (entry.points) {
        calibPoints[id] = entry.points;
        renderCalibrationPoints(id, entry.points);
      }
    });
    const errors = Object.entries(result.errors || {});
    if (errors.length) {
      log('Auto-Kalibrierung unvollständig: ' +
          errors.map(([id, msg]) => `${id}: ${msg}`).join(' | '), 'warn');
    } else {
      log(`Alle Kameras automatisch kalibriert (${result.calibrated.length})`, 'ok');
    }
    const status = await api('/api/detector/status');
    updateCalibrationWarning(status.calibrated || []);
    loadDetectorDebug();
  } catch (err) { log(err.message, 'warn'); }
  finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Automatisch kalibrieren (alle Kameras)'; }
  }
}

async function refineAllCalibrations() {
  const btn = $('#btn-refine-calibration');
  if (btn) { btn.disabled = true; btn.textContent = 'Verfeinere …'; }
  try {
    for (const id of ['cam_top', 'cam_left', 'cam_right']) {
      try {
        const r = await api(`/api/calibration/${id}/refine`, { method: 'POST', body: '{}' });
        if (r.applied) {
          log(`${id}: ${r.points} Ringpunkte, Fehler ${r.error_before_mm} → ${r.error_after_mm} mm`, 'ok');
        } else {
          log(`${id}: keine Verbesserung (${r.error_before_mm} → ${r.error_after_mm} mm), alte Kalibrierung behalten`, 'warn');
        }
      } catch (err) {
        log(`${id}: ${err.message}`, 'warn');
      }
    }
    loadDetectorDebug();
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Kanten-Verfeinerung (Ringpunkte)'; }
  }
}

function initCalibrationControls() {
  $('#btn-auto-calibrate').addEventListener('click', autoCalibrateAll);
  $('#btn-refine-calibration')?.addEventListener('click', refineAllCalibrations);
  $('#btn-baseline').addEventListener('click', async () => {
    await api('/api/detector/baseline', { method: 'POST' });
    log('Hintergrund wird neu gelernt', 'info');
    setTimeout(loadDetectorDebug, 1200);
  });
  $('#btn-detector-reset').addEventListener('click', async () => {
    await api('/api/detector/reset', { method: 'POST' });
    log('Detektor zurückgesetzt', 'info');
  });
  $('#btn-detector-reset-live')?.addEventListener('click', async () => {
    try {
      await api('/api/detector/reset', { method: 'POST' });
      log('Detektor zurückgesetzt – Aufnahme frei', 'ok');
      loadDetectorDebug();
    } catch (err) { log(err.message, 'warn'); }
  });
  $('#btn-refresh-debug').addEventListener('click', loadDetectorDebug);
}

async function loadDetectorDebug() {
  const box = $('#detector-debug');
  if (!box) return;
  try {
    const [debug, status] = await Promise.all([
      api('/api/detector/debug'),
      api('/api/detector/status'),
    ]);
    const cameras = status.cameras || {};
    const calibrated = status.calibrated || [];
    const lines = Object.entries(cameras).map(([id, cam]) => {
      const luma = debug.luma?.[id] ?? '-';
      const baseline = (debug.baseline_ready || []).includes(id);
      const candidates = debug.candidates?.[id] ?? 0;
      const confirmed = debug.confirmed?.[id] ?? 0;
      const okCal = calibrated.includes(id);
      const cls = okCal && baseline ? 'ok' : 'warn';
      return `<span class="${cls}">${id}</span>: ${cam.fourcc} ${cam.width}x${cam.height}@${Math.round(cam.fps)} | ` +
             `Exposure ${cam.exposure} | Helligkeit ${luma} | ` +
             `Baseline ${baseline ? 'bereit' : 'lernt'} | Kandidaten ${candidates} | ` +
             `bestätigt ${confirmed} | Kalibrierung ${okCal ? 'OK' : 'FEHLT'}`;
    });
    box.innerHTML = lines.join('<br>');
  } catch (err) { box.textContent = `Diagnose nicht verfügbar: ${err.message}`; }
}

/* -------------------------------- Statistik ----------------------------- */

async function loadStats() {
  const playerId = Number($('#stats-player').value);
  if (!playerId) return;
  const mode = $('#stats-mode').value || null;
  const from = $('#stats-from').value || null;
  const to = $('#stats-to').value || null;
  const query = new URLSearchParams();
  if (mode) query.set('mode', mode);
  if (from) query.set('date_from', from);
  if (to) query.set('date_to', to);
  try {
    const stats = await api(`/api/stats/${playerId}?${query}`);
    renderStats(stats);
  } catch (err) { log(err.message, 'warn'); }
}

function renderStats(stats) {
  $('#stats-general').innerHTML = Object.entries(stats.general || {})
    .map(([k, v]) => `<div><span>${k.replaceAll('_', ' ')}</span><strong>${v}</strong></div>`).join('');
  $('#stats-x01').innerHTML = Object.entries(stats.x01 || {})
    .map(([k, v]) => `<div><span>${k.replaceAll('_', ' ')}</span><strong>${v}</strong></div>`).join('');
  $('#stats-cricket').innerHTML = Object.entries(stats.cricket || {})
    .map(([k, v]) => `<div><span>${k.replaceAll('_', ' ')}</span><strong>${v}</strong></div>`).join('');
  $('#stats-other').innerHTML = Object.entries(stats.other || {})
    .map(([k, v]) => `<div><span>${k.replaceAll('_', ' ')}</span><strong>${v}</strong></div>`).join('');

  const heatSvg = $('#heatmap-container');
  heatSvg.innerHTML = DartBoard.boardSVG(boardSize);
  DartBoard.drawHeatmap(heatSvg.querySelector('svg'), stats.heatmap || [], boardSize);
  drawProgression(stats.progression || []);
}

function drawProgression(points) {
  const canvas = $('#average-chart');
  const ctx = canvas.getContext('2d');
  const w = canvas.width, h = canvas.height;
  ctx.clearRect(0, 0, w, h);
  ctx.fillStyle = '#141a22'; ctx.fillRect(0, 0, w, h);
  if (!points.length) {
    ctx.fillStyle = '#8b98a8'; ctx.font = '14px Segoe UI';
    ctx.fillText('Keine Daten im gewählten Zeitraum', 20, 30);
    return;
  }
  const max = Math.max(120, ...points.map((p) => p.average));
  ctx.strokeStyle = '#00e5ff'; ctx.lineWidth = 2; ctx.beginPath();
  points.forEach((p, i) => {
    const x = 20 + i * (w - 40) / Math.max(1, points.length - 1);
    const y = h - 20 - (p.average / max) * (h - 40);
    i ? ctx.lineTo(x, y) : ctx.moveTo(x, y);
  });
  ctx.stroke();
  ctx.fillStyle = '#8b98a8'; ctx.font = '12px Segoe UI';
  ctx.fillText(`Average-Verlauf (${points.length} Aufnahmen)`, 20, 20);
}

function renderConfig() {
  if (!config.game) return;
  // Früher stand hier '#ai-average'; das Feld heißt aber '#bot-average'.
  // Die Exception hat den hello-Handler abgebrochen, wodurch danach weder
  // die Kalibrierungswarnung noch der Erkennungsstatus aktualisiert wurden.
  const average = $('#bot-average');
  if (average) average.value = config.game.bot_target_average || 60;
}

function updateCalibrationWarning(calibrated) {
  const box = $('#calib-warning');
  if (!box) return;
  const ok = (calibrated || []).length >= 2;
  box.classList.toggle('hidden', ok);
  if (!ok) log('Noch keine Kalibrierung – automatische Wurferkennung ist deaktiviert.', 'warn');
}

/* --------------------------- Live-Kamera in Match ------------------------ */

function initLiveViews() {
  const source = $('#live-camera-source');
  const img = $('#live-camera-img');
  if (!source || !img) return;

  source.addEventListener('change', () => {
    img.dataset.camera = source.value;
    img.src = `/api/frame/${source.value}.jpg?t=${Date.now()}`;
    lastFrameAt[source.value] = Date.now();
  });

  const refreshComposite = () => {
    const img = $('#composite-img');
    if (img) img.src = `/api/frame/composite.jpg?t=${Date.now()}`;
  };
  const showView = (name) => {
    $('#live-camera-view').classList.toggle('hidden', name !== 'camera');
    $('#composite-view')?.classList.toggle('hidden', name !== 'composite');
    $('#board-container').classList.toggle('hidden', name !== 'board');
    $('#view-camera').classList.toggle('active', name === 'camera');
    $('#view-composite')?.classList.toggle('active', name === 'composite');
    $('#view-board').classList.toggle('active', name === 'board');
    if (name === 'composite') refreshComposite();
  };
  $('#view-camera').addEventListener('click', () => showView('camera'));
  $('#view-composite')?.addEventListener('click', () => showView('composite'));
  $('#btn-goto-calibration')?.addEventListener('click', () => {
    $$('.tab-button').find((b) => b.dataset.tab === 'calibration')?.click();
  });
  $('#view-board').addEventListener('click', () => showView('board'));

  // Fallback: falls WebSocket-Frames ausbleiben, alle 700 ms per HTTP laden.
  let slowTick = 0;
  setInterval(() => {
    slowTick += 1;
    const id = source.value;
    const age = Date.now() - (lastFrameAt[id] || 0);
    const state = $('#live-camera-state');
    if (state) state.textContent = age < 3000 ? 'live' : 'verbinde …';
    imagesForCamera(id).forEach((node) => {
      if (Date.now() - (lastFrameAt[id] || 0) >= 3000) {
        node.src = `/api/frame/${id}.jpg?t=${Date.now()}`;
      }
    });
    if (age >= 3000) lastFrameAt[id] = Date.now();
    // Board-Ansicht + entzerrte Kamera-Panels nur bei Bedarf (alle ~1.4 s) laden.
    if (slowTick % 4 === 0) {
      const compositeView = $('#composite-view');
      if (compositeView && !compositeView.classList.contains('hidden')) refreshComposite();
      const calibTab = $('#tab-calibration');
      if (calibTab && !calibTab.classList.contains('hidden')) {
        $$('img[data-board-camera]').forEach((node) => {
          node.src = `/api/frame/board/${node.dataset.boardCamera}.jpg?t=${Date.now()}`;
        });
      }
    }
  }, 700);
}

function imagesForCamera(cameraId) {
  return $$(`img[data-camera="${cameraId}"]`);
}

/* ------------------------------ Update-Check ---------------------------- */

async function checkForUpdates() {
  if (config?.updates?.check_on_start === false) return;
  try {
    const info = await api('/api/version/check');
    if (!info?.update_available) return;
    if (sessionStorage.getItem('vision180-update-dismissed') === '1') return;
    const banner = $('#update-banner');
    if (!banner) return;
    const text = $('#update-banner-text');
    if (text) {
      text.innerHTML = `<strong>Update verfügbar:</strong> ${info.new_commits} neue ` +
        `Änderung(en)${info.latest_subject ? ` – ${escapeHTML(info.latest_subject)}` : ''}` +
        ` (lokal: ${escapeHTML(info.local || '–')})`;
    }
    const link = $('#update-banner-link');
    if (link) {
      link.href = info.remote_url || '#';
      link.style.display = info.remote_url ? '' : 'none';
    }
    banner.classList.remove('hidden');
  } catch (_) { /* offline / kein Git: Update-Check ist optional */ }
}

function initUpdateCheck() {
  $('#btn-dismiss-update')?.addEventListener('click', () => {
    sessionStorage.setItem('vision180-update-dismissed', '1');
    $('#update-banner')?.classList.add('hidden');
  });
  checkForUpdates();
}

/* ---------------------------------- Init -------------------------------- */

document.addEventListener('DOMContentLoaded', () => {
  initUpdateCheck();
  initTabs();
  initBoard();
  initCorrection();
  initLiveViews();
  initLiveControls();
  initPlayerForm();
  initMatchSetup();
  initCalibrationControls();
  $('#stats-player').addEventListener('change', loadStats);
  $('#stats-mode').addEventListener('change', loadStats);
  $('#stats-from').addEventListener('change', loadStats);
  $('#stats-to').addEventListener('change', loadStats);
  api('/api/players').then((list) => { players = list; renderPlayers(); renderMatchSetup(); renderStatsPlayers(); }).catch(() => {});
  api('/api/match/state').then((state) => { currentState = state; renderState(); }).catch(() => {});
  connectWS();
});
