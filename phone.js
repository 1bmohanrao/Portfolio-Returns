// iPhone app: runs the checker's own Python engine inside Safari (Pyodide), with the data kept on this phone only.
(function(){
const VERSION = '202701020752';
window.APP_VERSION = VERSION;
const PYFILES = ['engine.py','irr.py','tax.py','risk.py','api.py','prices.py','trades.py','lots.py'];
const boot = document.createElement('div');
boot.id = 'boot';
boot.innerHTML = '<div class="bx"><b>Portfolio Returns</b><p id="bootMsg">Starting… (the first time takes about a minute)</p><div class="pb"><i id="bootBar"></i></div></div>';
document.addEventListener('DOMContentLoaded', () => document.body.appendChild(boot));
const say = (t, pct) => { const m = document.getElementById('bootMsg'); if (m) m.textContent = t; const b = document.getElementById('bootBar'); if (b && pct != null) b.style.width = pct + '%'; };
const sync = (py, populate) => new Promise((ok, bad) => py.FS.syncfs(populate, e => e ? bad(e) : ok()));

window.PY = (async () => {
  if ('serviceWorker' in navigator) navigator.serviceWorker.register('sw.js').catch(() => {});
  try { if (navigator.storage && navigator.storage.persist) await navigator.storage.persist(); } catch (e) {}
  say('Loading the engine…', 10);
  const py = await loadPyodide({ indexURL: new URL('pyodide/', location.href).href });
  say('Opening your data on this phone…', 70);
  py.FS.mkdirTree('/app/data');
  py.FS.mount(py.FS.filesystems.IDBFS, {}, '/app/data');
  await sync(py, true);
  for (const f of PYFILES) {
    const t = await (await fetch('py/' + f + '?v=' + VERSION)).text();
    py.FS.writeFile('/app/' + f, t);
  }
  py.runPython(`
import sys, json
sys.path.insert(0, "/app")
import api
api.PHONE = True
def _call(method, path, qjson, bjson):
    try:
        return json.dumps({"ok": api.handle(method, path, json.loads(qjson), json.loads(bjson), True, None)}, default=str, ensure_ascii=False)
    except api.NotFound:
        return json.dumps({"err": "not found", "code": 404})
    except Exception as e:
        import traceback; traceback.print_exc()
        return json.dumps({"err": f"{type(e).__name__}: {e}" if not isinstance(e, ValueError) else str(e), "code": 500})
def _has_data():
    import os
    return os.path.exists("/app/data/holdings.json")
`);
  say('Ready', 100);
  boot.remove();
  if (!py.globals.get('_has_data')()) welcome();
  return py;
})().catch(e => { say('Could not start: ' + e.message + '. Close the app and open it again.'); throw e; });

let busy = Promise.resolve();
window.PHONE_API = async (p, body) => {
  const py = await window.PY;
  const [path, qs] = p.split('?');
  const q = {};
  new URLSearchParams(qs || '').forEach((v, k) => (q[k] = q[k] || []).push(v));
  // one request at a time, then save the data to the phone's storage
  const run = busy.then(async () => {
    const out = JSON.parse(py.globals.get('_call')(body ? 'POST' : 'GET', path, JSON.stringify(q), JSON.stringify(body || {})));
    await sync(py, false);
    if (out.err) throw new Error(out.err);
    return out.ok;
  });
  busy = run.catch(() => {});
  return run;
};

function download(name, text) {
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([text], { type: 'application/json' }));
  a.download = name; document.body.appendChild(a); a.click();
  setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 2000);
}
function pickFile() {
  // iPhone Safari only reports the picked file when the input is part of the page
  return new Promise(ok => {
    let i = document.getElementById('phoneFile');
    if (i) i.remove();
    i = document.createElement('input'); i.type = 'file'; i.id = 'phoneFile';
    i.style.cssText = 'position:fixed;left:-1000px;top:0;opacity:0';
    document.body.appendChild(i);
    let done = false;
    const got = () => { if (done) return; done = true; ok(i.files && i.files[0]); };
    i.addEventListener('change', got); i.addEventListener('input', got);
    i.click();
  });
}
function status(html) {
  const d = document.getElementById('dlg');
  document.getElementById('dlgIn').innerHTML = `<h2>Your data on this iPhone</h2>${html}`;
  if (!d.open) d.showModal();
}
async function importFile() {
  const f = await pickFile(); if (!f) return;
  status(`<p><b>Bringing in your data…</b></p><p class="muted">${esc(f.name)}. This takes a few seconds.</p>`);
  try {
    let b;
    try { b = JSON.parse(await f.text()); } catch (e) { throw new Error('this is not the file from "Copy data to iPhone" on the Mac'); }
    const r = await window.PHONE_API('/api/import', b);
    const h = await window.PHONE_API('/api/holdings');
    const n = (h.holdings || []).length;
    status(`<p style="font-size:18px"><b>✓ Done.</b> Your data is now on this iPhone: ${r.files} files, ${n} investments.</p>
      <p>From now on just tap the ₹ icon on your home screen to see your returns.</p>
      <div class="row"><span class="grow"></span><button class="btn" onclick="location.reload()">Show my returns</button></div>`);
  } catch (e) {
    status(`<p><b>Could not bring in that file.</b></p><p>${esc(e.message || String(e))}</p>
      <div class="row"><span class="grow"></span><button class="btn sec" onclick="window.phoneData()">Back</button></div>`);
  }
}
async function exportFile() {
  const b = await window.PHONE_API('/api/export');
  download(`returns-checker-data-${new Date().toLocaleDateString('en-CA')}.json`, JSON.stringify(b));
}
window.phoneData = () => {
  dlg(`<h2>Your data on this iPhone</h2>
  <p>Everything (holdings, statements, history, settings) is kept only on this phone. Nothing is sent anywhere.</p>
  <p><button class="btn" onclick="phoneImport()">Bring in data from the Mac…</button><br><span class="muted">Pick the file made by "Copy data to iPhone" on the Mac (AirDrop it or save it to iCloud Drive). It replaces the data on this phone.</span></p>
  <p><button class="btn sec" onclick="phoneExport()">Save a copy of the data…</button><br><span class="muted">A backup file, and the way to take the phone's data back to the Mac ("Bring in data from iPhone" there). Keep a backup after each monthly check.</span></p>
  <p class="muted">Version ${VERSION}</p>
  <div class="row"><span class="grow"></span><button class="btn sec" onclick="dlgClose()">Close</button></div>`);
};
window.phoneImport = importFile; window.phoneExport = exportFile;
function welcome() {
  dlg(`<h2>Welcome</h2><p>This app keeps your portfolio only on this iPhone. To start, bring in your data from the Mac:</p>
  <ol><li>On the Mac, in the checker, click <b>📱 Use on iPhone → Copy data to iPhone</b>.</li>
  <li>AirDrop the file to this iPhone (or save it to iCloud Drive).</li>
  <li>Tap the button below and pick that file.</li></ol>
  <p><button class="btn" onclick="phoneImport()">Bring in data from the Mac…</button></p>`);
}
document.addEventListener('DOMContentLoaded', () => {
  if (document.getElementById('tabbar')) return;          // the app screens have their own Data menu
  const h = document.querySelector('header'); if (!h) return;
  const b = document.createElement('button');               // full view: a way back to the app
  b.className = 'dataBtn'; b.textContent = '‹ App'; b.onclick = () => { location.href = './'; };
  h.appendChild(b);
  const t = (location.hash || '').slice(1);
  if (t) setTimeout(() => { const n = document.querySelector(`#nav button[data-t="${t}"]`); if (n) n.click(); }, 50);
});
})();
