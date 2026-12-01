'use strict';

// Security notes:
// - Untrusted text (moods, Claude's answers) is only ever written with
//   textContent. No innerHTML anywhere, enforced by CSP Trusted Types.
// - The CSRF token is read from the page and sent as a header; it is never
//   stored in localStorage or cookies.
(() => {
  const MAX_CHARS = 240;
  const REQUEST_TIMEOUT_MS = 45000;
  const GENERIC_ERROR = 'Something went wrong. Please try again.';

  const byId = (id) => document.getElementById(id);
  const csrfMeta = document.querySelector('meta[name="csrf-token"]');
  const csrfToken = csrfMeta ? csrfMeta.getAttribute('content') : '';

  const players = [1, 2].map((n) => ({
    textarea: byId(`mood-${n}`),
    counter: byId(`counter-${n}`),
    button: byId(`submit-${n}`),
    locked: false,
  }));
  const findButton = byId('find');
  const quotaText = byId('quota');
  const errorBox = byId('error');
  const banner = byId('mode-banner');
  const results = byId('results');
  const resultsList = byId('results-list');
  const startOver = byId('start-over');

  let busy = false;
  let remaining = null;

  function showError(message) {
    errorBox.textContent = message;
    errorBox.hidden = false;
  }

  function clearError() {
    errorBox.textContent = '';
    errorBox.hidden = true;
  }

  function clearResults() {
    resultsList.replaceChildren();
    results.hidden = true;
  }

  function setRemaining(value) {
    if (!Number.isInteger(value) || value < 0) return;
    remaining = value;
    quotaText.textContent = value === 0
      ? 'No picks left today. Come back tomorrow!'
      : `${value} ${value === 1 ? 'pick' : 'picks'} left today`;
    refreshFind();
  }

  function refreshFind() {
    const ready = players.every((p) => p.locked);
    findButton.hidden = !ready;
    findButton.disabled = !ready || busy || remaining === 0;
  }

  function updatePlayer(p) {
    const length = p.textarea.value.length;
    p.counter.textContent = `${length} / ${MAX_CHARS}`;
    p.button.disabled = !p.locked && p.textarea.value.trim().length === 0;
  }

  function setLocked(p, locked) {
    p.locked = locked;
    p.textarea.readOnly = locked;
    p.textarea.classList.toggle('locked', locked);
    p.button.textContent = locked ? 'Edit' : 'Submit';
    p.button.classList.toggle('secondary', locked);
    updatePlayer(p);
    refreshFind();
    if (!locked) {
      clearResults();
      p.textarea.focus();
    }
  }

  function toggle(p) {
    if (busy) return;
    clearError();
    if (p.locked) {
      setLocked(p, false);
      return;
    }
    const text = p.textarea.value.trim();
    if (!text) return;
    if (text.length > MAX_CHARS) {
      showError(`Please keep it to ${MAX_CHARS} characters.`);
      return;
    }
    setLocked(p, true);
  }

  async function requestJson(url, options) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
    try {
      const response = await fetch(url, {
        ...options,
        credentials: 'same-origin',
        cache: 'no-store',
        redirect: 'error',
        signal: controller.signal,
      });
      let data = null;
      try {
        data = await response.json();
      } catch (_) {
        data = null;
      }
      return { ok: response.ok, data };
    } finally {
      clearTimeout(timer);
    }
  }

  function renderPicks(picks) {
    resultsList.replaceChildren();
    for (const pick of picks) {
      if (!pick || typeof pick.title !== 'string' || typeof pick.why !== 'string') {
        continue;
      }
      const item = document.createElement('li');
      const title = document.createElement('h3');
      title.textContent = Number.isInteger(pick.year)
        ? `${pick.title} (${pick.year})`
        : pick.title;
      const why = document.createElement('p');
      why.textContent = pick.why;
      item.append(title, why);
      resultsList.appendChild(item);
    }
    results.hidden = resultsList.childElementCount === 0;
  }

  async function findCommonGround() {
    if (busy || !players.every((p) => p.locked)) return;
    busy = true;
    clearError();
    clearResults();
    refreshFind();
    findButton.textContent = 'Finding your picks…';
    players.forEach((p) => { p.button.disabled = true; });

    try {
      const { ok, data } = await requestJson('/api/recommend', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-CSRF-Token': csrfToken,
        },
        body: JSON.stringify({
          player1: players[0].textarea.value.trim().slice(0, MAX_CHARS),
          player2: players[1].textarea.value.trim().slice(0, MAX_CHARS),
        }),
      });
      if (data && Number.isInteger(data.remaining)) setRemaining(data.remaining);
      if (data && data.code === 'daily_limit') setRemaining(0);
      if (ok && data && Array.isArray(data.recommendations)) {
        renderPicks(data.recommendations);
      } else {
        showError(data && typeof data.error === 'string' ? data.error : GENERIC_ERROR);
      }
    } catch (err) {
      showError(err && err.name === 'AbortError'
        ? 'That took too long. Please try again.'
        : 'Couldn\'t reach the server. Is it still running?');
    } finally {
      busy = false;
      findButton.textContent = 'Find our common ground';
      players.forEach(updatePlayer);
      refreshFind();
    }
  }

  async function loadStatus() {
    try {
      const { ok, data } = await requestJson('/api/status', { method: 'GET' });
      if (!ok || !data) return;
      setRemaining(data.remaining);
      if (data.mode === 'mock') {
        banner.textContent = 'Demo mode: you\'ll get sample picks, not Claude.';
        banner.hidden = false;
      } else if (data.mode === 'unconfigured') {
        banner.textContent = 'Claude isn\'t connected yet, so "Find our common ground" won\'t return picks. Everything else works.';
        banner.hidden = false;
      }
    } catch (_) {
      // Status is informational only; the page still works without it.
    }
  }

  players.forEach((p) => {
    p.textarea.addEventListener('input', () => updatePlayer(p));
    p.textarea.addEventListener('keydown', (event) => {
      if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) {
        event.preventDefault();
        toggle(p);
      }
    });
    p.button.addEventListener('click', () => toggle(p));
    updatePlayer(p);
  });
  findButton.addEventListener('click', findCommonGround);
  startOver.addEventListener('click', () => {
    clearError();
    clearResults();
    players.forEach((p) => {
      p.textarea.value = '';
      setLocked(p, false);
    });
    players[0].textarea.focus();
  });

  loadStatus();
})();
