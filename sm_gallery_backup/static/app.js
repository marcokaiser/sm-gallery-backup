import { iconSvg } from '/graphite/icons.js';

const $ = id => document.getElementById(id);
const nf = new Intl.NumberFormat('de-DE');
const el = (tag, props = {}, ...children) => {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
};
const icon = (name, size) => {
  const t = document.createElement('template');
  t.innerHTML = iconSvg(name, size);
  return t.content.firstChild;
};
const bytes = n => {
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  while (n >= 1000 && i < units.length - 1) { n /= 1000; i++; }
  return `${n.toLocaleString('de-DE', { maximumFractionDigits: i > 1 && n < 100 ? 1 : 0 })} ${units[i]}`;
};
const duration = s => {
  const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60);
  return h ? `${h} h ${m} min` : m ? `${m} min` : `${Math.ceil(s)} s`;
};
const badge = (tone, iconName, text) =>
  el('span', { className: `gr-badge${tone ? ` gr-badge--${tone}` : ''}` }, icon(iconName, 'sm'), text);

let state = null;
let treeKey = '';
let albumRows = new Map();
let folderRows = [];
const deselected = new Set();
let samples = [];
let localError = null;
let formReady = false;

async function call(action, body = {}) {
  localError = null;
  let result = null;
  try {
    const r = await fetch(`/api/${action}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json', 'X-SM-Gallery-Backup': '1' }, body: JSON.stringify(body),
    });
    result = await r.json();
    if (!r.ok) { localError = result.error; result = null; }
  } catch {
    localError = 'Die App läuft nicht mehr. Starte sie im Terminal neu.';
  }
  await refresh();
  return result;
}

async function refresh() {
  try {
    state = await (await fetch('/api/state')).json();
    if (localError?.startsWith('Die App')) localError = null;
  } catch {
    localError = 'Die App läuft nicht mehr. Starte sie im Terminal neu.';
  }
  if (state) render();
}

function render() {
  const s = state, busy = s.phase !== 'idle';
  renderMessage();
  $('user').textContent = s.connected ? s.user : '';
  $('disconnect').hidden = !s.connected;
  $('disconnect').disabled = busy;
  $('setup').hidden = s.connected;
  $('work').hidden = !s.connected;
  if (!s.connected) { formReady = false; return; }

  if (!formReady) { $('target').value = s.target; $('videos').checked = s.videos; formReady = true; }
  $('target').disabled = $('videos').disabled = busy;
  $('scan').textContent = s.scanned ? 'Struktur neu einlesen' : 'Struktur einlesen';
  $('scan').hidden = busy;
  $('scan').classList.toggle('gr-btn--primary', !s.scanned);
  $('stop').hidden = !busy;
  $('stop').disabled = s.stopping;
  $('stop').textContent = s.stopping ? 'Wird angehalten' : 'Anhalten';

  renderTree(busy);
  const chosen = selected();
  const files = chosen.reduce((n, a) => n + a.count, 0);
  $('start').hidden = busy || !s.scanned;
  $('start').disabled = !chosen.length;
  $('start').textContent = `${nf.format(files)} ${files === 1 ? 'Datei' : 'Dateien'} laden`;
  renderRun();
  renderProblems();
}

function renderMessage() {
  const until = state?.throttled * 1000;
  const m = localError ? { tone: 'danger', text: localError }
    : until > Date.now() + 5000 ? { tone: 'info', text: `SmugMug begrenzt gerade die Anfragen. Weiter geht es um ${new Date(until).toLocaleTimeString('de-DE', { hour: '2-digit', minute: '2-digit' })} Uhr.` }
      : state?.message;
  const key = m ? m.tone + m.text : '';
  if ($('message').dataset.key === key) return;
  $('message').dataset.key = key;
  const icons = { info: 'info', success: 'check-circle', warning: 'alert-triangle', danger: 'alert-circle' };
  $('message').replaceChildren(...(m ? [el('div', { className: `gr-banner gr-banner--${m.tone}` },
    icon(icons[m.tone]), el('div', { className: 'gr-banner__body', textContent: m.text }))] : []));
}

const selected = () => state.albums.filter(a => a.ready && !deselected.has(a.id));

function renderTree(busy) {
  const { albums, scanned, phase } = state;
  $('tree').hidden = !albums.length;
  $('empty').hidden = !!albums.length;
  const emptyText = phase === 'scanning' ? ['Struktur wird gelesen', 'Ordner und Galerien erscheinen gleich hier.']
    : scanned ? ['Keine Galerien gefunden', 'Dieses Konto enthält keine Galerien.']
      : ['Noch nichts eingelesen', 'Lies zuerst die Struktur deiner Site ein. Dabei wird nichts heruntergeladen.'];
  if ($('empty').dataset.key !== emptyText[0]) {
    $('empty').dataset.key = emptyText[0];
    $('empty').replaceChildren(icon('folder'), el('div', { className: 'gr-empty__title', textContent: emptyText[0] }),
      el('div', { textContent: emptyText[1] }));
  }
  const key = albums.map(a => a.id + a.path).join('\n');
  if (key !== treeKey) { treeKey = key; buildTree(albums); }

  for (const a of albums) {
    const row = albumRows.get(a.id);
    row.box.checked = a.ready && !deselected.has(a.id);
    row.box.disabled = busy || !scanned || !a.ready;
    const status = albumStatus(a);
    if (row.key !== status.join()) {
      row.key = status.join();
      row.status.replaceChildren(...(status.length ? [badge(...status)] : []));
      row.status.title = a.error;
    }
    row.count.textContent = a.ready ? nf.format(a.count) : '';
    row.size.textContent = a.ready ? bytes(a.size) : '';
  }
  const byId = new Map(albums.map(a => [a.id, a]));
  for (const f of folderRows) setGroup(f.box, f.ids.map(id => byId.get(id)), busy || !scanned);
  setGroup($('all'), albums, busy || !scanned);
  const chosen = selected(), read = albums.filter(a => a.ready || a.error).length;
  $('summary').textContent = !albums.length ? '' : phase === 'scanning'
    ? `${nf.format(read)} von ${nf.format(albums.length)} Galerien gelesen`
    : `${nf.format(chosen.length)} von ${nf.format(albums.length)} ausgewählt · ${bytes(chosen.reduce((n, a) => n + a.size, 0))}`;
}

function albumStatus(a) {
  if (a.error) return ['danger', 'alert-circle', 'Nicht lesbar'];
  if (!a.ready) return state.phase === 'scanning' ? ['', 'clock', 'Wird gelesen'] : [];
  if (a.failed) return ['warning', 'alert-triangle', `${nf.format(a.failed)} fehlen`];
  if (a.count && a.done === a.count) return ['success', 'check', 'Vollständig'];
  if (a.done) return ['accent', 'download', `${nf.format(a.done)} geladen`];
  return [];
}

function setGroup(box, albums, disabled) {
  const ready = albums.filter(a => a.ready), on = ready.filter(a => !deselected.has(a.id)).length;
  box.checked = on > 0 && on === ready.length;
  box.indeterminate = on > 0 && on < ready.length;
  box.disabled = disabled || !ready.length;
}

function toggle(ids, on) {
  for (const id of ids) on ? deselected.delete(id) : deselected.add(id);
  render();
}

function buildTree(albums) {
  const root = { folders: new Map(), albums: [], ids: [] };
  for (const a of albums) {
    const parts = a.path.split('/'), name = parts.pop();
    let node = root;
    for (const p of parts) {
      if (!node.folders.has(p)) node.folders.set(p, { folders: new Map(), albums: [], ids: [] });
      node = node.folders.get(p);
      node.ids.push(a.id);
    }
    node.albums.push({ a, name });
  }
  albumRows = new Map();
  folderRows = [];
  const rows = [];
  const add = (name, iconName, depth, ids) => {
    const box = el('input', { type: 'checkbox', onchange: () => toggle(ids, box.checked) });
    const label = el('label', { className: 'gr-check', title: name }, box, icon(iconName), el('span', { textContent: name }));
    label.style.setProperty('--depth', depth);
    const [status, count, size] = [el('td'), el('td', { className: 'gr-right' }), el('td', { className: 'gr-right' })];
    rows.push(el('tr', { className: iconName === 'folder' ? 'app-folder' : '' }, el('td', {}, label), status, count, size));
    return { box, status, count, size, ids };
  };
  const walk = (node, depth) => {
    for (const [name, child] of node.folders) { folderRows.push(add(name, 'folder', depth, child.ids)); walk(child, depth + 1); }
    for (const { a, name } of node.albums) albumRows.set(a.id, add(name, 'image', depth, [a.id]));
  };
  walk(root, 0);
  $('rows').replaceChildren(...rows);
}

function renderRun() {
  const r = state.run;
  $('progress').hidden = !r;
  if (!r) return;
  const finished = r.loaded + r.skipped + r.missing + r.failed;
  const stats = [['Fertig', `${nf.format(finished)} / ${nf.format(r.files)}`], ['Neu geladen', nf.format(r.loaded)],
    ['Schon vorhanden', nf.format(r.skipped)], ['Fehlen', nf.format(r.missing + r.failed)]];
  $('stats').replaceChildren(...stats.map(([label, value]) => el('div', { className: 'gr-stat' },
    el('div', { className: 'gr-stat__label', textContent: label }), el('div', { className: 'gr-stat__value', textContent: value }))));
  const share = r.files ? (r.size ? r.handled / r.size : finished / r.files) : 1;
  const percent = finished === r.files ? 100 : Math.min(99, Math.floor(share * 100));
  $('bar').setAttribute('aria-valuenow', percent);
  $('bar').firstElementChild.style.width = `${percent}%`;

  const now = Date.now() / 1000;
  const text = [`${percent} %`, `${bytes(r.received)} übertragen`];
  if (r.ended) {
    samples = [];
    text.push(`Dauer ${duration(r.ended - r.started)}`);
  } else {
    samples.push([now, r.received, r.handled]);
    samples = samples.filter(([t]) => now - t < 60);
    const [t0, received0, handled0] = samples[0], span = now - t0;
    if (span > 5) {
      text.push(`${bytes(Math.max(0, r.received - received0) / span)}/s`);
      const pace = (r.handled - handled0) / span;
      if (pace > 0 && r.size > r.handled) text.push(`noch etwa ${duration((r.size - r.handled) / pace)}`);
    }
  }
  if (state.free != null) text.push(`${bytes(state.free)} frei im Zielordner`);
  $('rate').textContent = text.join(' · ');
}

function renderProblems() {
  const { problems, problemCount } = state;
  $('problems').hidden = !problems.length;
  const key = `${state.run?.started}-${problems.length}`;
  $('problems-title').textContent = problemCount > problems.length
    ? `Auffällige Dateien (${nf.format(problems.length)} von ${nf.format(problemCount)})` : `Auffällige Dateien (${nf.format(problemCount)})`;
  if ($('problems').dataset.key === key) return;
  $('problems').dataset.key = key;
  const tones = { missing: ['danger', 'x', 'Kein Original'], failed: ['danger', 'alert-circle', 'Fehler'], warned: ['warning', 'alert-triangle', 'Prüfen'] };
  $('problem-rows').replaceChildren(...problems.map(p => el('tr', {}, el('td', {}, badge(...tones[p.kind])),
    el('td', { textContent: p.path, title: p.path }), el('td', { textContent: p.text }))));
}

const onSubmit = (id, handler) => $(id).addEventListener('submit', async e => {
  e.preventDefault();
  const button = $(id).querySelector('button:not([type])');
  button.disabled = true;
  try { await handler(); } finally { button.disabled = false; if (state) render(); }
});

onSubmit('keys', async () => {
  const result = await call('connect', { key: $('key').value, secret: $('secret').value });
  if (!result) return;
  $('authorize').href = result.url;
  $('verify').hidden = false;
  $('authorize').focus();
});
onSubmit('verify', async () => {
  if (await call('verify', { code: $('code').value })) {
    $('keys').reset(); $('verify').reset(); $('verify').hidden = true;
  }
});
onSubmit('download', async () => {
  samples = [];
  await call('download', { target: $('target').value, videos: $('videos').checked, albums: selected().map(a => a.id) });
});
$('scan').onclick = () => call('scan');
$('stop').onclick = () => call('stop');
$('disconnect').onclick = () => call('disconnect');
$('all').onchange = e => toggle(state.albums.map(a => a.id), e.target.checked);

const isDark = () => (document.documentElement.dataset.theme || (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light')) === 'dark';
const paintTheme = () => $('theme').replaceChildren(icon(isDark() ? 'sun' : 'moon'));
$('theme').onclick = () => {
  const next = isDark() ? 'light' : 'dark';
  document.documentElement.dataset.theme = next;
  localStorage.setItem('theme', next);
  paintTheme();
};
paintTheme();

(async function loop() {
  await refresh();
  setTimeout(loop, 1000);
})();
