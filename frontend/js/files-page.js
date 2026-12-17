/* Files page: browse, copy, move, upload, download and tidy the folders the server lists
   (backend/files.py). Admins only. Names are only ever written escaped, and
   buttons carry a row number, never a name. */

import { ensureAuthenticated } from './auth.js';
import { mountShell } from './shell.js';
import { api, getJson, token } from './api.js';
import { isAdmin } from './role.js';
import { esc, bytes } from './format.js';
import { toast } from './toast.js';
import { ensureUnlocked } from './lock.js';

const $ = (id) => document.getElementById(id);
let roots = [];
let root = null;        // {name, write}
let path = '';          // inside the root, "a/b"
let view = null;        // the last listing
let maxUpload = 0;
let asked = 0;          // only the newest listing request is drawn
let picked = new Set(); // names ticked in the folder on screen
let clip = null;        // {root, paths, cut}: waiting to be pasted

const BINS = ['.wyrm-trash', '#recycle'];
/** Deleting inside a bin is for good; deleting a bin itself empties it. */
const forGood = (name) => view.in_bin || BINS.includes(name);

const join = (folder, name) => (folder ? `${folder}/${name}` : name);

async function post(url, body) {
    const response = await api(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || `the server answered ${response.status}`);
    return data;
}

function status(text) {
    $('files-status').textContent = text;
    $('files-status').hidden = !text;
}

function rowHtml(entry, i) {
    const folder = entry.type === 'folder' || entry.to_folder;
    const file = entry.type === 'file' || entry.to_file;
    const icon = entry.type === 'link' ? 'fa-link'
        : folder && BINS.includes(entry.name) ? 'fa-dumpster' : folder ? 'fa-folder' : 'fa-file';
    const label = entry.usable && (folder || file)
        ? `<button type="button" data-do="open" data-row="${i}">${esc(entry.name)}</button>`
        : esc(entry.name);
    const action = (what, glyph, title, write = true) =>
        `<button type="button" class="icon-btn" data-do="${what}" data-row="${i}" title="${title}" aria-label="${title}"${write ? ' data-write' : ''}><i class="fa-solid ${glyph}"></i></button>`;
    const actions = !entry.usable ? '' : [
        file ? action('download', 'fa-download', 'Download', false) : '',
        action('rename', 'fa-pen', 'Rename'),
    ].join('');
    const box = entry.usable
        ? `<input type="checkbox" data-pick="${i}" aria-label="Pick ${esc(entry.name)}"${picked.has(entry.name) ? ' checked' : ''}>`
        : '';
    return `<tr>
        <td class="files__pick">${box}</td>
        <td class="files__name"><i class="fa-solid ${icon}"></i>${label}</td>
        <td>${entry.type === 'file' ? esc(bytes(entry.size)) : ''}</td>
        <td>${esc(new Date(entry.modified * 1000).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' }))}</td>
        <td class="files__actions">${actions}</td>
    </tr>`;
}

/** The buttons that depend on what is ticked and what was copied. */
function renderTools() {
    const any = picked.size > 0;
    for (const id of ['files-copy', 'files-cut', 'files-delete']) $(id).disabled = !any;
    $('files-delete-label').textContent = any && [...picked].some(forGood) ? 'Delete for good' : 'Delete';
    const usable = view.entries.filter((entry) => entry.usable).length;
    $('files-all').checked = usable > 0 && picked.size === usable;
    for (const id of ['files-clip', 'files-paste', 'files-clear']) $(id).hidden = !clip;
    if (clip) {
        const what = clip.paths.length === 1 ? clip.paths[0].split('/').pop() : `${clip.paths.length} items`;
        $('files-clip').textContent = `${clip.cut ? 'Cut' : 'Copied'}: ${what}`;
    }
    $('files-empty').hidden = !(view.in_bin && view.entries.length);
}

function render() {
    $('files-roots').innerHTML = roots.map((r, i) =>
        `<button type="button" data-root="${i}" class="${r.name === root.name ? 'is-active' : ''}">${esc(r.name)}</button>`).join('');
    $('files-readonly').hidden = root.write;
    $('files-panel').classList.toggle('is-readonly', !root.write);

    const parts = path ? path.split('/') : [];
    $('files-crumbs').innerHTML = [root.name, ...parts].map((name, i) =>
        `<button type="button" data-depth="${i}">${esc(name)}</button>`).join('<span>/</span>');

    $('files-rows').innerHTML = view.entries.map(rowHtml).join('')
        || '<tr><td colspan="5">This folder is empty.</td></tr>';
    $('files-note').textContent = view.truncated ? `Only the first ${view.entries.length} entries are shown.` : '';
    $('files-note').hidden = !view.truncated;
    renderTools();
}

/** Show a folder. On failure the one on screen stays. */
async function open(nextRoot, nextPath) {
    const mine = ++asked;
    try {
        const response = await api(`/api/files/list?${new URLSearchParams({ root: nextRoot.name, path: nextPath })}`);
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(data.detail || `the server answered ${response.status}`);
        if (mine !== asked) return;
        // Ticks survive a refresh of the same folder, and nothing else.
        const same = root === nextRoot && path === data.path;
        const still = new Set(data.entries.map((entry) => entry.name));
        picked = new Set(same ? [...picked].filter((name) => still.has(name)) : []);
        root = nextRoot;
        path = data.path;
        view = data;
        render();
        history.replaceState(null, '', `#${new URLSearchParams({ root: root.name, path })}`);
    } catch (err) {
        toast(`Could not open it: ${err.message}`, { tone: 'crit' });
    }
}

const reload = () => open(root, path);

const wait = (ms) => new Promise((done) => setTimeout(done, ms));

/** Follow a background job to its end, showing how far it has got. */
async function follow(job) {
    let now = job;
    while (now.state === 'running') {
        status(now.total ? `${now.label}: ${Math.floor(now.done / now.total * 100)}%` : `${now.label}…`);
        await wait(700);
        now = await getJson(`/api/files/jobs/${now.id}`);
    }
    status('');
    if (now.state === 'failed') throw new Error(now.error);
    toast(`${now.label}: done`, { tone: 'ok' });
}

async function change(url, body) {
    try {
        const { job } = await post(url, body);
        if (job) await follow(job);
    } catch (err) {
        status('');
        toast(err.message, { tone: 'crit' });
    }
    await reload();
}

function remove(names) {
    const what = names.length === 1 ? `"${names[0]}"` : `${names.length} items`;
    const question = names.some(forGood)
        ? `Delete ${what} for good? This cannot be undone.`
        : `Move ${what} to the trash?`;
    if (!window.confirm(question)) return;
    picked.clear();
    change('/api/files/delete', { root: root.name, paths: names.map((name) => join(path, name)) });
}

function take(cut) {
    clip = { root: root.name, paths: [...picked].map((name) => join(path, name)), cut };
    picked.clear();
    render();
}

async function paste() {
    const { root: from, paths, cut } = clip;
    const target = { to_root: root.name, into: path };
    // A cut is spent once pasted; a copy can be pasted again.
    if (cut) clip = null;
    renderTools();
    await change('/api/files/paste', { root: from, paths, cut, ...target });
}

function emptyBin() {
    const name = path.split('/').pop() || root.name;
    if (!window.confirm(`Delete everything in "${name}" for good? This cannot be undone.`)) return;
    picked.clear();
    change('/api/files/empty', { root: root.name, path });
}

async function download(name) {
    try {
        const { ticket } = await post('/api/files/ticket', { root: root.name, path: join(path, name) });
        window.location.assign(`/api/files/download?ticket=${encodeURIComponent(ticket)}`);
    } catch (err) {
        toast(`Could not download it: ${err.message}`, { tone: 'crit' });
    }
}

function onRow(event) {
    const button = event.target.closest('button[data-do]');
    if (!button) return;
    const entry = view.entries[Number(button.dataset.row)];
    const target = { root: root.name, path: join(path, entry.name) };
    switch (button.dataset.do) {
    case 'open':
        if (entry.type === 'folder' || entry.to_folder) open(root, target.path);
        else download(entry.name);
        break;
    case 'download':
        download(entry.name);
        break;
    case 'rename': {
        const name = window.prompt(`Rename "${entry.name}" to:`, entry.name);
        if (name && name !== entry.name) change('/api/files/rename', { ...target, name });
        break;
    }
    }
}

function onPick(event) {
    const box = event.target.closest('input[data-pick]');
    if (!box) return;
    const { name } = view.entries[Number(box.dataset.pick)];
    if (box.checked) picked.add(name);
    else picked.delete(name);
    renderTools();
}

/** XMLHttpRequest rather than fetch: it reports how far an upload has got. */
function sendFile(file, rootName, folder) {
    return new Promise((resolve, reject) => {
        const request = new XMLHttpRequest();
        request.open('PUT', `/api/files/upload?${new URLSearchParams({ root: rootName, path: folder, name: file.name })}`);
        request.setRequestHeader('Authorization', `Bearer ${token.get()}`);
        request.setRequestHeader('Content-Type', 'application/octet-stream');
        request.upload.onprogress = (e) => {
            if (e.lengthComputable) status(`Uploading ${file.name}: ${Math.floor(e.loaded / e.total * 100)}%`);
        };
        request.onload = () => {
            if (request.status === 200) return resolve();
            let detail = '';
            try { detail = JSON.parse(request.responseText).detail; } catch { /* not JSON */ }
            reject(new Error(detail || `the server answered ${request.status}`));
        };
        request.onerror = () => reject(new Error('the connection dropped'));
        request.send(file);
    });
}

async function upload(list) {
    const rootName = root.name;
    const folder = path;   // where they were dropped, even if the view moves on
    for (const file of list) {
        try {
            if (file.size > maxUpload) throw new Error(`larger than the ${bytes(maxUpload)} limit`);
            // The upload does not go through api(), so ask for the code here.
            if (!await ensureUnlocked()) throw new Error('still locked, so not uploaded');
            status(`Uploading ${file.name}`);
            await sendFile(file, rootName, folder);
            toast(`Uploaded ${file.name}`, { tone: 'ok' });
        } catch (err) {
            toast(`${file.name}: ${err.message}`, { tone: 'crit' });
        }
    }
    status('');
    await reload();
}

function unset(why) {
    $('files-unset').hidden = false;
    if (why) $('files-unset-why').textContent = why;
}

async function start() {
    if (!await ensureAuthenticated()) return;
    mountShell();
    if (!isAdmin()) return unset('Only admins can use the Files page.');

    try {
        const data = await getJson('/api/files/roots');
        roots = data.roots;
        maxUpload = data.max_upload;
        if (data.error) toast(data.error, { tone: 'warn' });
        if (!roots.length) return unset(data.error);
    } catch (err) {
        console.error('Files request failed:', err);
        return unset('The server did not answer. Is it running the new code?');
    }

    $('files-panel').hidden = false;
    $('files-rows').addEventListener('click', onRow);
    $('files-rows').addEventListener('change', onPick);
    $('files-all').addEventListener('change', () => {
        picked = new Set($('files-all').checked ? view.entries.filter((entry) => entry.usable).map((entry) => entry.name) : []);
        render();
    });
    $('files-copy').addEventListener('click', () => take(false));
    $('files-cut').addEventListener('click', () => take(true));
    $('files-delete').addEventListener('click', () => remove([...picked]));
    $('files-paste').addEventListener('click', paste);
    $('files-clear').addEventListener('click', () => { clip = null; renderTools(); });
    $('files-empty').addEventListener('click', emptyBin);
    $('files-roots').addEventListener('click', (e) => {
        const button = e.target.closest('button');
        if (button) open(roots[Number(button.dataset.root)], '');
    });
    $('files-crumbs').addEventListener('click', (e) => {
        const button = e.target.closest('button');
        if (button) open(root, path.split('/').slice(0, Number(button.dataset.depth)).join('/'));
    });
    $('files-refresh').addEventListener('click', reload);
    $('files-new').addEventListener('click', () => {
        const name = window.prompt('Name of the new folder:');
        if (name) change('/api/files/folder', { root: root.name, path, name });
    });
    $('files-upload').addEventListener('click', () => $('files-input').click());
    $('files-input').addEventListener('change', async () => {
        await upload([...$('files-input').files]);
        $('files-input').value = '';
    });

    const saved = new URLSearchParams(window.location.hash.slice(1));
    const first = roots.find((r) => r.name === saved.get('root')) || roots[0];
    root = first;
    await open(first, first.name === saved.get('root') ? saved.get('path') || '' : '');
    if (!view && saved.get('path')) await open(first, '');
}

start();
