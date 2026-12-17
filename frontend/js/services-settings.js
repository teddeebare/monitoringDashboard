/* Settings, Services: add, change, reorder and remove the monitored services.
   The whole list is saved at once (backend/api_services.py). */

import { getJson } from './api.js';
import { send, statusLine } from './settings-form.js';
import { toast } from './toast.js';
import { esc } from './format.js';

const ICONS = [
    ['fa-server', 'Server'], ['fa-film', 'Film'], ['fa-tv', 'TV'], ['fa-play', 'Play'], ['fa-music', 'Music'],
    ['fa-image', 'Picture'], ['fa-images', 'Pictures'], ['fa-book', 'Book'], ['fa-download', 'Download'],
    ['fa-folder', 'Folder'], ['fa-database', 'Database'], ['fa-cloud', 'Cloud'], ['fa-globe', 'Web'],
    ['fa-network-wired', 'Network'], ['fa-shield-halved', 'Shield'], ['fa-gear', 'Gear'], ['fa-gears', 'Gears'],
    ['fa-screwdriver-wrench', 'Tools'], ['fa-magnifying-glass-plus', 'Search'], ['fa-inbox', 'Requests'],
    ['fa-chart-line', 'Chart'], ['fa-house', 'Home'],
];

const $ = (id) => document.getElementById(id);
let services = [];
let saved = [];          // the list as the server last gave it
let dirty = false;

const copy = (list) => list.map((s) => ({ ...s }));

/** After an integration is saved: bring in what the server added or moved,
    without losing edits that are not saved yet. */
async function catchUp() {
    let now;
    try {
        now = (await getJson('/api/services/config')).services;
    } catch (err) {
        console.error('Services request failed:', err);
        return;
    }
    const before = new Map(saved.map((s) => [s.name, s]));
    const added = now.filter((s) => !before.has(s.name));
    const moved = now.filter((s) => before.has(s.name) && before.get(s.name).url !== s.url);
    saved = copy(now);
    if (!added.length && !moved.length) return;
    if (dirty) {
        services.push(...added.filter((a) => !services.some((s) => s.name === a.name)));
        for (const m of moved) services.filter((s) => s.name === m.name).forEach((s) => { s.url = m.url; });
    } else {
        services = now;
    }
    render();
    const what = [added.length && `added ${added.map((s) => s.name).join(', ')}`,
        moved.length && `new address for ${moved.map((s) => s.name).join(', ')}`].filter(Boolean).join('; ');
    statusLine($('svc-status'), `Services list: ${what}.${dirty ? ' Your other changes are not saved yet.' : ''}`, true);
    toast(`Services list: ${what}`, { tone: 'ok' });
}

function icons(current) {
    // Keep an icon that was typed into the file by hand.
    const list = ICONS.some(([name]) => name === current) ? ICONS : [...ICONS, [current, current]];
    return list.map(([name, label]) =>
        `<option value="${esc(name)}"${name === current ? ' selected' : ''}>${esc(label)}</option>`).join('');
}

function rowHtml(service, i) {
    const button = (what, glyph, title, off = false) =>
        `<button type="button" class="icon-btn" data-do="${what}" title="${title}" aria-label="${title}"${off ? ' disabled' : ''}><i class="fa-solid ${glyph}"></i></button>`;
    return `<div class="svc-row" data-row="${i}">
        <i class="fa-solid ${esc(service.icon)} svc-row__icon" aria-hidden="true"></i>
        <input type="text" data-field="name" value="${esc(service.name)}" maxlength="60" placeholder="Name" aria-label="Name" required>
        <input type="url" data-field="url" value="${esc(service.url)}" placeholder="http://192.168.1.10:8080" aria-label="Address" required>
        <input type="text" data-field="category" value="${esc(service.category)}" maxlength="40" placeholder="Group" aria-label="Group" list="svc-groups">
        <select data-field="icon" aria-label="Icon">${icons(service.icon)}</select>
        <label class="check" title="A reply of 502, 503 or 504 means the app behind the web server is not answering">
            <input type="checkbox" data-field="gateway_down"${service.gateway_down ? ' checked' : ''}><span>502 is down</span>
        </label>
        <span class="svc-row__actions">
            ${button('up', 'fa-arrow-up', 'Move up', i === 0)}
            ${button('down', 'fa-arrow-down', 'Move down', i === services.length - 1)}
            ${button('remove', 'fa-trash-can', 'Remove')}
        </span>
    </div>`;
}

function render() {
    $('svc-list').innerHTML = services.map(rowHtml).join('')
        || '<p class="empty__sub">No services yet.</p>';
    $('svc-groups').innerHTML = [...new Set(services.map((s) => s.category).filter(Boolean))]
        .map((name) => `<option value="${esc(name)}"></option>`).join('');
}

function changed() {
    dirty = true;
    statusLine($('svc-status'), 'Not saved yet.', true);
}

function onInput(event) {
    const field = event.target.dataset.field;
    const row = event.target.closest('.svc-row');
    if (!field || !row) return;
    const service = services[Number(row.dataset.row)];
    service[field] = event.target.type === 'checkbox' ? event.target.checked : event.target.value;
    if (field === 'icon') row.querySelector('.svc-row__icon').className = `fa-solid ${service.icon} svc-row__icon`;
    changed();
}

function onClick(event) {
    const button = event.target.closest('button[data-do]');
    if (!button) return;
    const i = Number(button.closest('.svc-row').dataset.row);
    if (button.dataset.do === 'remove') {
        if (services[i].name && !window.confirm(`Stop watching "${services[i].name}"?`)) return;
        services.splice(i, 1);
    } else {
        const j = button.dataset.do === 'up' ? i - 1 : i + 1;
        [services[i], services[j]] = [services[j], services[i]];
    }
    render();
    changed();
}

function add() {
    services.push({ name: '', url: '', icon: 'fa-server', category: 'General', gateway_down: true });
    render();
    changed();
    $('svc-list').querySelector('.svc-row:last-of-type input[data-field="name"]').focus();
}

async function save(event) {
    event.preventDefault();
    $('svc-save').disabled = true;
    try {
        const data = await send('/api/services/config', 'PUT', { services });
        services = data.services;
        saved = copy(services);
        dirty = false;
        render();
        const down = services.filter((s) => !s.online).map((s) => s.name);
        statusLine($('svc-status'), down.length
            ? `Saved. Not answering just now: ${down.join(', ')}.`
            : 'Saved. Everything is answering.', true);
        toast('Services saved', { tone: 'ok' });
    } catch (err) {
        statusLine($('svc-status'), err.message);
    } finally {
        $('svc-save').disabled = false;
    }
}

export async function startServicesSettings() {
    $('svc-list').addEventListener('input', onInput);
    $('svc-list').addEventListener('click', onClick);
    $('svc-add').addEventListener('click', add);
    $('svc-form').addEventListener('submit', save);
    window.addEventListener('beforeunload', (event) => {
        if (dirty) event.preventDefault();
    });
    try {
        services = (await getJson('/api/services/config')).services;
        saved = copy(services);
    } catch (err) {
        // Saving now would replace a list that was never seen.
        $('svc-add').disabled = true;
        $('svc-save').disabled = true;
        statusLine($('svc-status'), err.message);
        return;
    }
    render();
    window.addEventListener('settings-saved', catchUp);
}
