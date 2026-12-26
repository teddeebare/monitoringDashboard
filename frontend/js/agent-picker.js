/* Settings → New agent: what a machine reads and which readings are saved. Its
   readings are grouped by module and device, with filters. They are asked for
   only while this part of the page is on screen, which is also what tells the
   agent that someone is looking, and so to read everything.

   Everything an agent sends (names, labels, readings) is shown through esc(). */

import { api } from './api.js';
import { toast } from './toast.js';
import { esc, ago, bytes, speed } from './format.js';
import { send } from './settings-form.js';

const $ = (id) => document.getElementById(id);
const OLD_MS = 30_000;      // a value older than this is drawn faded
const OPEN_ALL = 40;        // as few as this are shown without opening anything
const MOST_ROWS = 200;      // of one device at once

// In the order they are listed.
const MODULES = {
    sensors: 'Board sensors', controller: 'Management controller', power: 'Energy counters',
    processor: 'Processor', memory: 'Memory', storage: 'Storage', network: 'Network',
    expansion: 'Expansion cards',
};
const EVERY = [[0, 'Off'], [10, 'Every 10 seconds'], [30, 'Every 30 seconds'], [60, 'Every minute'],
    [300, 'Every 5 minutes'], [900, 'Every 15 minutes'], [3600, 'Every hour']];

let agent = '';             // the agent whose readings are shown
let list = null;            // what it has: {listed, sensors, modules, ids}
let values = new Map();     // reading id -> [ms, value]
let chosen = new Set();     // the readings saved
let limit = 0;
let choose = () => {};
let visible = false;
let asking = false;
const filter = { module: '', kind: '' };
const opened = new Map();   // group -> what was last clicked
const drawn = new Map();

export function format(value, unit) {
    if (value === null || value === undefined) return 'no reading';
    if (typeof value !== 'number') return value === '' ? 'empty' : String(value);
    if (unit === 'B') return bytes(value);
    if (unit === 'B/s') return speed(value);
    const text = value.toLocaleString(undefined, { maximumFractionDigits: 2 });
    if (unit === 'C') return `${text} °C`;
    if (unit === '%') return `${text}%`;
    return unit ? `${text} ${unit}` : text;
}

const moduleName = (name) => MODULES[name] || name;
const rank = (name) => (Object.keys(MODULES).indexOf(name) + 1) || 99;
/** Modules in their own order; anything else by name, numbers as numbers. */
const inOrder = (key) => (a, b) => (key === 'module' && rank(a) - rank(b))
    || a.localeCompare(b, undefined, { numeric: true });
const title = (word) => word.charAt(0).toUpperCase() + word.slice(1);

/** Redraw only what changed, so an open list or a focused box is left alone. */
function draw(id, html) {
    if (drawn.get(id) === html) return;
    drawn.set(id, html);
    $(id).innerHTML = html;
}

// --- Modules ----------------------------------------------------------------------

function moduleRow(module) {
    const state = module.waiting ? 'waiting for the machine…'
        : module.every === 0 ? 'off: not read at all'
            : module.why_not ? module.why_not
                : !module.sensors ? 'nothing of this kind on this machine'
                    : `${module.sensors.toLocaleString()} readings`
                        + (module.cost_ms ? ` · takes ${module.cost_ms.toLocaleString()} ms to read` : '');
    const options = EVERY.map(([seconds, label]) =>
        `<option value="${seconds}"${module.every === seconds ? ' selected' : ''}>${label}</option>`).join('');
    return `
        <div class="na-row">
            <div class="na-row__main">
                <b>${esc(moduleName(module.name))}</b>
                <span class="na-row__meta">${esc(state)}</span>
            </div>
            <div class="field">
                <select data-module="${esc(module.name)}" aria-label="How often ${esc(moduleName(module.name))} is read">${options}</select>
            </div>
        </div>`;
}

function drawModules() {
    draw('newagent-modules', [...list.modules].sort((a, b) => rank(a.name) - rank(b.name)).map(moduleRow).join('')
        || '<p class="field__hint">This agent is from before modules.</p>');
}

async function setEvery(name, seconds) {
    const module = list.modules.find((m) => m.name === name);
    const every = Object.fromEntries(list.modules.map((m) => [m.name, m.every]));
    every[name] = seconds;
    try {
        await send(`/api/agents-v2/${agent}/modules`, 'PUT', { modules: every });
        Object.assign(module, { every: seconds, waiting: true });
    } catch (err) {
        toast(err.message, { tone: 'crit' });
        drawn.delete('newagent-modules');   // put the choice back as it was
    }
    drawModules();
}

// --- Filters and groups -----------------------------------------------------------

/** Whether a reading passes the filters, leaving one of them out of it. */
function passes(sensor, terms, without) {
    return (without === 'module' || !filter.module || sensor.module === filter.module)
        && (without === 'kind' || !filter.kind || sensor.kind === filter.kind)
        && (!$('newagent-saved-only').checked || chosen.has(sensor.id))
        && terms.every((term) => sensor.words.includes(term));
}

/** A row of filter buttons, each with how many readings it would leave. */
function chips(id, key, sensors, name) {
    const counts = new Map();
    for (const sensor of sensors) counts.set(sensor[key], (counts.get(sensor[key]) || 0) + 1);
    const chip = (value, label, count) => `
        <button type="button" class="na-chip" data-filter="${key}" data-value="${esc(value)}"
            aria-pressed="${filter[key] === value}">${esc(label)} <span>${count.toLocaleString()}</span></button>`;
    draw(id, chip('', 'All', sensors.length)
        + [...counts.keys()].sort(inOrder(key)).map((value) => chip(value, name(value), counts.get(value))).join(''));
}

function groupBy(sensors, key) {
    const groups = new Map();
    for (const sensor of sensors) {
        if (!groups.has(sensor[key])) groups.set(sensor[key], []);
        groups.get(sensor[key]).push(sensor);
    }
    const order = inOrder(key);
    return [...groups].sort(([a], [b]) => order(a, b));
}

function counted(sensors) {
    const saved = sensors.filter((s) => chosen.has(s.id)).length;
    return `${sensors.length.toLocaleString()} reading${sensors.length === 1 ? '' : 's'}${saved ? ` · ${saved} saved` : ''}`;
}

/** A group that opens. What is in it is only drawn once it is open. */
function group(key, label, sensors, auto, body) {
    const open = opened.has(key) ? opened.get(key) : auto;
    return `
        <details class="na-group" data-group="${esc(key)}"${open ? ' open' : ''}>
            <summary>${esc(label)}<span class="na-row__meta">${esc(counted(sensors))}</span></summary>
            ${open ? body() : ''}
        </details>`;
}

function rows(sensors) {
    const full = chosen.size >= limit;
    const shown = sensors.slice(0, MOST_ROWS).map((s) => `
        <label class="check na-match">
            <input type="checkbox" data-sensor="${esc(s.id)}"${chosen.has(s.id) ? ' checked' : full ? ' disabled' : ''}>
            <span class="na-row__main">${esc(s.label || s.id)}<span class="na-row__meta">${esc(title(s.kind))} · ${esc(s.source)}</span></span>
            <span class="na-value" data-reading="${esc(s.id)}" data-unit="${esc(s.unit)}"></span>
        </label>`).join('');
    return sensors.length > MOST_ROWS
        ? `${shown}<p class="field__hint">${sensors.length - MOST_ROWS} more: narrow them with the search.</p>` : shown;
}

/** The values are written in after drawing, so new ones redraw nothing. */
function fill() {
    for (const cell of $('newagent-matches').querySelectorAll('[data-reading]')) {
        const point = values.get(cell.dataset.reading);
        const age = point ? Date.now() - point[0] : 0;
        cell.textContent = format(point?.[1], cell.dataset.unit);
        cell.classList.toggle('na-value--old', age > OLD_MS);
        cell.title = age > OLD_MS ? `Read ${ago(age / 1000)}` : '';
    }
}

function drawChoices() {
    const terms = $('newagent-search').value.toLowerCase().split(/\s+/).filter(Boolean);
    chips('newagent-module-chips', 'module', list.sensors.filter((s) => passes(s, terms, 'module')), moduleName);
    chips('newagent-kind-chips', 'kind', list.sensors.filter((s) => passes(s, terms, 'kind')), title);
    const found = list.sensors.filter((s) => passes(s, terms));
    const few = found.length <= OPEN_ALL;
    draw('newagent-matches', groupBy(found, 'module').map(([module, inModule]) =>
        group(module, moduleName(module), inModule, few || filter.module === module, () =>
            groupBy(inModule, 'device').map(([device, sensors]) =>
                group(`${module}|${device}`, device || 'This machine', sensors, few, () => rows(sensors))).join(''))).join('')
        || '<p class="field__hint">Nothing matches.</p>');
    fill();
}

function redrawAll() {
    if (!list) {
        for (const id of ['newagent-modules', 'newagent-module-chips', 'newagent-kind-chips']) draw(id, '');
        draw('newagent-matches', '<p class="field__hint">Waiting to hear this agent’s list of readings.</p>');
        return;
    }
    drawModules();
    drawChoices();
}

// --- Asking -----------------------------------------------------------------------

async function ask(what) {
    const wanted = agent;
    const response = await api(`/api/agents-v2/${wanted}/${what}`);
    if (wanted !== agent) return null;   // another machine was chosen meanwhile
    if (!response.ok) {
        list = null;
        redrawAll();
        return null;
    }
    return response.json();
}

async function load() {
    const reply = await ask('readings');
    if (!reply) return;
    const moduleOf = (sensor) => {
        const source = sensor.source.split(':')[0];
        return reply.modules.find((m) => m.sources.includes(source))?.name || source;
    };
    const sensors = reply.sensors.map((s) => ({
        ...s,
        module: moduleOf(s),
        words: `${s.label} ${s.device} ${s.source} ${s.kind} ${s.id}`.toLowerCase(),
    }));
    list = { listed: reply.listed, modules: reply.modules, sensors, ids: new Set(sensors.map((s) => s.id)) };
    values = new Map(reply.sensors.filter((s) => s.reading).map((s) => [s.id, s.reading]));
    redrawAll();
}

/** Called every few seconds. Asks for nothing while this is not being looked at. */
export async function pollPicker() {
    if (!agent || !visible || asking || document.hidden) return;
    asking = true;
    try {
        if (!list) {
            await load();
            return;
        }
        const reply = await ask('values');
        if (!reply) return;
        if (reply.listed !== list.listed) {
            await load();
        } else {
            values = new Map(Object.entries(reply.values));
            fill();
        }
    } finally {
        asking = false;
    }
}

// --- For the rest of the section --------------------------------------------------

export function showMachine(id) {
    if (id === agent) return;
    agent = id;
    list = null;
    values = new Map();
    opened.clear();
    Object.assign(filter, { module: '', kind: '' });
    redrawAll();
    pollPicker().catch(() => {});
}

export function setChosen(ids, most) {
    chosen = new Set(ids);
    limit = most;
    if (list) drawChoices();
}

export const reading = (id) => values.get(id);

/** Whether the machine reads this now; unknown until its list has arrived. */
export const reads = (id) => (list ? list.ids.has(id) : null);

/** Puts the tick boxes back as they were, after a choice was refused. */
export function redrawChoices() {
    drawn.delete('newagent-matches');
    if (list) drawChoices();
}

export function startPicker(onChoose) {
    choose = onChoose;
    new IntersectionObserver((entries) => {
        visible = entries[entries.length - 1].isIntersecting;
        if (visible) pollPicker().catch(() => {});
    }).observe($('newagent-picker'));

    for (const id of ['newagent-module-chips', 'newagent-kind-chips']) {
        $(id).addEventListener('click', (event) => {
            const chip = event.target.closest('[data-filter]');
            if (!chip || !list) return;
            filter[chip.dataset.filter] = chip.dataset.value;
            drawChoices();
        });
    }
    for (const id of ['newagent-search', 'newagent-saved-only']) {
        $(id).addEventListener('input', () => { if (list) drawChoices(); });
    }
    $('newagent-modules').addEventListener('change', (event) => {
        const select = event.target.closest('[data-module]');
        if (select) setEvery(select.dataset.module, Number(select.value));
    });
    $('newagent-matches').addEventListener('click', (event) => {
        const summary = event.target.closest('summary');
        if (!summary) return;
        event.preventDefault();
        const details = summary.parentElement;
        const key = details.dataset.group;
        opened.set(key, !details.open);
        drawChoices();
        $('newagent-matches').querySelector(`[data-group="${CSS.escape(key)}"] > summary`)?.focus();
    });
    $('newagent-matches').addEventListener('change', (event) => {
        const box = event.target.closest('[data-sensor]');
        if (box) choose(box.dataset.sensor, box.checked);
    });
}
