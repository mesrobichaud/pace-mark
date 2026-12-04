/* PaceMark browser demo.
 *
 * index.html loads this script just before app.js. It runs the app's Python engine, store and API
 * in this tab with Pyodide, and answers the page's /api/ requests from that Python, so app.js runs
 * unchanged. Data is kept in Pyodide's in-memory file system. Nothing is saved or sent, and a
 * reload starts a new scenario.
 *
 * URL options: ?scenario=<name> picks the situation, and ?seed=<n> repeats a history.
 */
'use strict';

(() => {
  const PYODIDE = 'https://cdn.jsdelivr.net/pyodide/v0.27.7/full/';
  const params = new URLSearchParams(location.search);
  const seed = /^\d+$/.test(params.get('seed') || '') ? Number(params.get('seed')) : Math.floor(Math.random() * 1e9);
  const wanted = params.get('scenario') || '';

  // Start fresh on every load. Forget the previous demo's cached state, queue and drafts, but
  // keep the theme choice, pm.theme.
  try {
    Object.keys(localStorage).filter((k) => k.startsWith('gpt.')).forEach((k) => localStorage.removeItem(k));
  } catch (e) { /* Storage is blocked, so there is nothing to clear. */ }

  let bridge = null;
  let ready = null; // set at the end, once everything boot() uses is defined

  // ------------------------------------------------------------------ answering /api/ requests
  const realFetch = window.fetch.bind(window);
  const apiPath = (u) => {
    const url = new URL(u, location.href);
    return url.origin === location.origin && url.pathname.startsWith('/api/') ? url.pathname + url.search : null;
  };
  function answer(method, path, body) {
    const r = JSON.parse(bridge.handle(method, path, body || ''));
    return new Response(r.text, { status: r.status, headers: { 'Content-Type': r.ctype, ...r.headers } });
  }
  window.fetch = async (input, init) => {
    const path = apiPath(typeof input === 'string' ? input : input.url);
    if (!path) return realFetch(input, init);
    try {
      await ready;
    } catch (e) {
      setTimeout(() => showFailure(e), 0); // after the app writes its "server not reachable" text
      throw e;
    }
    return answer((init && init.method) || 'GET', path, init && init.body);
  };

  // File links (summaries, CSV downloads) are plain <a href="/api/file?..."> elements.
  document.addEventListener('click', (e) => {
    const a = e.target.closest && e.target.closest('a[href]');
    const path = a && apiPath(a.getAttribute('href'));
    if (!path) return;
    e.preventDefault();
    if (!bridge) return;
    const r = JSON.parse(bridge.handle('GET', path, ''));
    if (r.status !== 200) return;
    const url = URL.createObjectURL(new Blob([r.text], { type: r.ctype }));
    const m = /filename="([^"]+)"/.exec(r.headers['Content-Disposition'] || '');
    if (m) {
      const dl = document.createElement('a');
      dl.href = url;
      dl.download = m[1];
      document.body.appendChild(dl);
      dl.click();
      dl.remove();
    } else {
      window.open(url, '_blank', 'noopener');
    }
    setTimeout(() => URL.revokeObjectURL(url), 60000);
  }, true);

  // ------------------------------------------------------------------ the demo strip
  const strip = document.createElement('div');
  strip.className = 'demo-strip';
  strip.setAttribute('role', 'region');
  strip.setAttribute('aria-label', 'About this demo');
  strip.innerHTML = `
    <div class="demo-inner">
      <span class="demo-badge">Demo</span>
      <span class="demo-text">Made-up data.</span>
      <span class="demo-controls">
        <label class="demo-pick">Scenario
          <select id="demo-scenario" disabled><option value="">Random</option></select>
        </label>
        <button type="button" class="btn btn-small" id="demo-shuffle">Shuffle</button>
      </span>
    </div>`;
  document.body.prepend(strip);

  function go(scenario) {
    location.href = location.pathname + (scenario ? `?scenario=${encodeURIComponent(scenario)}` : '');
  }
  const pick = strip.querySelector('#demo-scenario');
  pick.addEventListener('change', () => go(pick.value));
  strip.querySelector('#demo-shuffle').addEventListener('click', () => go(wanted));

  // ------------------------------------------------------------------ start-up
  function status(text) {
    const el = document.getElementById('loading');
    if (el) el.textContent = text;
  }

  function loadScript(src) {
    return new Promise((resolve, reject) => {
      const s = document.createElement('script');
      s.src = src;
      s.onload = resolve;
      s.onerror = () => reject(new Error(`Could not load ${src}`));
      document.head.appendChild(s);
    });
  }

  async function boot() {
    status('Starting the demo: loading Python into this tab…');
    const [, files] = await Promise.all([
      loadScript(`${PYODIDE}pyodide.js`),
      realFetch('py-bundle.json').then((r) => {
        if (!r.ok) throw new Error('Could not load py-bundle.json');
        return r.json();
      }),
    ]);
    const py = await window.loadPyodide({ indexURL: PYODIDE });
    status('Starting the demo: making up a marking history…');
    const home = '/home/pyodide/demo-src';
    for (const [path, text] of Object.entries(files)) {
      const full = `${home}/${path}`;
      py.FS.mkdirTree(full.slice(0, full.lastIndexOf('/')));
      py.FS.writeFile(full, text);
    }
    py.runPython(`import sys; sys.path.insert(0, ${JSON.stringify(home)})`);
    bridge = py.pyimport('demo.bridge');
    const info = JSON.parse(bridge.start(seed, wanted));

    const names = JSON.parse(bridge.scenarios());
    pick.innerHTML = [`<option value="">Random${wanted ? '' : ` (now: ${info.label.toLowerCase()})`}</option>`]
      .concat(Object.entries(names).map(([k, v]) => `<option value="${k}">${v}</option>`)).join('');
    pick.value = wanted in names ? wanted : '';
    pick.disabled = false;

    // The app asks how to count the time since the last event when it finds no recent heartbeat,
    // which means the page was closed. Every scenario except "away" should look like a plain reload.
    if (info.heartbeat) {
      try {
        localStorage.setItem('gpt.alive', JSON.stringify({ assignment_id: info.assignment_id, ms: Date.now() }));
      } catch (e) { /* Storage is blocked, so the app shows the gap prompt instead. */ }
    }
    window.paceMarkDemo = { seed, ...info };
    if (info.scenario === 'fresh') openSettingsWhenReady();
  }

  // In the "New assignment" scenario, show the assignment's details in Settings so they can be
  // checked or changed before marking starts. The made-up values stay unless the visitor edits them.
  function openSettingsWhenReady() {
    const started = Date.now();
    const timer = setInterval(() => {
      const tracker = document.getElementById('screen-tracker');
      const button = document.getElementById('btn-settings');
      if (tracker && !tracker.hidden && button && !document.querySelector('dialog[open]')) {
        clearInterval(timer);
        button.click();
      } else if (Date.now() - started > 15000) {
        clearInterval(timer);
      }
    }, 100);
  }

  function showFailure(e) {
    document.documentElement.classList.add('demo-failed'); // hides the app's offline banner
    status(`The demo couldn't start (${e && e.message}). Check your connection and reload.`);
  }

  ready = boot();
  ready.catch(showFailure);
})();
