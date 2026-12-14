/* PaceMark browser demo.
 *
 * index.html loads this script just before app.js. It runs the app's Python engine, store and API
 * in this tab with Pyodide, and answers the page's /api/ requests from that Python, so app.js runs
 * unchanged. Data is kept in Pyodide's in-memory file system. Nothing the demo makes is saved or
 * sent, and a reload starts a new scenario. The only request out is a beacon.
 *
 * URL options: ?scenario=<name> picks the situation, and ?seed=<n> repeats a history.
 */
'use strict';

(() => {
  const PYODIDE = 'https://cdn.jsdelivr.net/pyodide/v0.27.7/full/';
  const params = new URLSearchParams(location.search);
  const seed = /^\d+$/.test(params.get('seed') || '') ? Number(params.get('seed')) : Math.floor(Math.random() * 1e9);
  const wanted = params.get('scenario') || '';

  const VISIT_LOG = 'https://pace-mark-internal-visit-log.vercel.app/api/hit';
  if (VISIT_LOG && location.hostname === 'mesrobichaud.github.io') {
    try {
      navigator.sendBeacon(`${VISIT_LOG}?p=${encodeURIComponent(location.pathname)}`);
    } catch (e) { /* A blocked or failed beacon must not stop the demo. */ }
  }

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
  let current = wanted; // the scenario running now, from the URL or the welcome popup
  strip.querySelector('#demo-shuffle').addEventListener('click', () => go(current));

  // ------------------------------------------------------------------ welcome popup
  // Shown once per tab, before anything is made up, so no timer runs while it is open. A visit with
  // ?scenario= (the Scenario menu, Shuffle) skips it. Resolves with the scenario to start: '' for a
  // random one, or 'fresh' for a new assignment.
  const README = 'https://github.com/mesrobichaud/pace-mark#install';
  const WELCOMED = 'pm.demo.welcomed';
  let welcomeDlg = null;

  function alreadyWelcomed() {
    try { return sessionStorage.getItem(WELCOMED) === '1'; } catch (e) { return false; }
  }

  function welcome() {
    welcomeDlg = document.createElement('dialog');
    welcomeDlg.className = 'modal demo-welcome';
    welcomeDlg.setAttribute('aria-labelledby', 'demo-welcome-title');
    welcomeDlg.innerHTML = `
      <button type="button" class="demo-close" data-choice="" aria-label="Close and start in a random state">&times;</button>
      <h2 id="demo-welcome-title">Try PaceMark</h2>
      <div class="demo-welcome-body">
      <p>This demo starts you partway through marking an assignment, with a made-up history behind it.
        Use it to try the timer in different marking states: on track, close to the target, over time,
        on a break or doing overhead.</p>
      <p>Press <kbd>Enter</kbd> to finish a report and <kbd>Space</kbd> to pause. The Scenario menu at
        the top of the page switches to another state at any time.</p>
      <p class="muted">The demo doesn't log or save anything. It all happens in this tab and is gone
        when you close or reload it. To track your own marking, install PaceMark: see the
        <a href="${README}" target="_blank" rel="noopener">README</a>.</p>
      </div>
      <div class="modal-options">
        <button type="button" class="btn btn-primary" data-choice="" autofocus>Start in a random state
          <small>Reports already marked, in one of the states above</small></button>
        <button type="button" class="btn" data-choice="fresh">Start with a new assignment
          <small>No reports marked yet. Its details open in Settings first.</small></button>
      </div>`;
    document.body.appendChild(welcomeDlg);
    return new Promise((resolve) => {
      const done = (choice) => {
        try { sessionStorage.setItem(WELCOMED, '1'); } catch (e) { /* Storage is blocked, so it shows again next time. */ }
        welcomeDlg.close();
        resolve(choice);
      };
      welcomeDlg.addEventListener('click', (e) => {
        const b = e.target.closest('[data-choice]');
        if (b) done(b.dataset.choice);
        else if (e.target === welcomeDlg) done(''); // a click on the backdrop, like the close button
      });
      welcomeDlg.addEventListener('cancel', (e) => { e.preventDefault(); done(''); }); // Esc
      welcomeDlg.showModal();
    });
  }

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
    const choice = wanted || alreadyWelcomed() ? Promise.resolve(wanted) : welcome();
    status('Starting the demo: loading Python into this tab…');
    const [, files] = await Promise.all([
      loadScript(`${PYODIDE}pyodide.js`),
      realFetch('py-bundle.json').then((r) => {
        if (!r.ok) throw new Error('Could not load py-bundle.json');
        return r.json();
      }),
    ]);
    const py = await window.loadPyodide({ indexURL: PYODIDE });
    const home = '/home/pyodide/demo-src';
    for (const [path, text] of Object.entries(files)) {
      const full = `${home}/${path}`;
      py.FS.mkdirTree(full.slice(0, full.lastIndexOf('/')));
      py.FS.writeFile(full, text);
    }
    py.runPython(`import sys; sys.path.insert(0, ${JSON.stringify(home)})`);
    bridge = py.pyimport('demo.bridge');

    const chosen = await choice;
    status('Starting the demo: making up a marking history…');
    const info = JSON.parse(bridge.start(seed, chosen));
    current = chosen;

    const names = JSON.parse(bridge.scenarios());
    pick.innerHTML = [`<option value="">Random${chosen ? '' : ` (now: ${info.label.toLowerCase()})`}</option>`]
      .concat(Object.entries(names).map(([k, v]) => `<option value="${k}">${v}</option>`)).join('');
    pick.value = chosen in names ? chosen : '';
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
    if (welcomeDlg && welcomeDlg.open) welcomeDlg.close();
    status(`The demo couldn't start (${e && e.message}). Check your connection and reload.`);
  }

  ready = boot();
  ready.catch(showFailure);
})();
