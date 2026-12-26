/* Settings → New agent: receiving on or off, approving agents, which agent each
   machine's data comes from, and which readings are saved. Server:
   backend/api_agents.py (agent_store.py).

   Everything an agent sends (names, labels, readings) is shown through esc(). */

import { getJson } from './api.js';
import { toast } from './toast.js';
import { esc, ago } from './format.js';
import { copy } from './clipboard.js';
import { send, statusLine } from './settings-form.js';
import {
    format, pollPicker, reading, reads, redrawChoices, setChosen, showMachine, startPicker,
} from './agent-picker.js';

const $ = (id) => document.getElementById(id);
const REFRESH_MS = 5000;
const QUIET_SECONDS = 60;

let overview = null;
let picked = '';        // the agent whose readings are being chosen
let saved = [];         // those chosen for it, with what is saved
const drawn = new Map();

/** Redraw only what changed, so an open list or a focused box is left alone. */
function draw(id, html) {
    if (drawn.get(id) === html) return;
    drawn.set(id, html);
    $(id).innerHTML = html;
}

const status = (message) => statusLine($('newagent-status'), message);

function heard(seen) {
    if (!seen) return 'not heard yet';
    const age = Date.now() / 1000 - seen;
    return age < QUIET_SECONDS ? 'reporting' : `last heard ${ago(age)}`;
}

// --- Receiving --------------------------------------------------------------------

function drawReceiving() {
    const r = overview.receiving;
    const line = $('newagent-listening');
    line.dataset.tone = !r.enabled ? '' : r.error ? 'crit' : r.listening ? 'ok' : 'warn';
    line.textContent = !r.enabled ? 'Off: the port is closed.'
        : r.error ? `Not listening: ${r.error}`
            : r.listening ? `Listening on port ${r.port}.` : 'Opening the port…';
    const join = r.enabled && r.fingerprint;
    $('newagent-join').hidden = !join;
    if (join) {
        $('newagent-command').textContent =
            `sudo ./wyrmwatch-agent join ${location.hostname}:${r.port} ${r.fingerprint}\n`
            + 'sudo ./wyrmwatch-agent run';
    }
}

function fillForms() {
    const r = overview.receiving;
    $('newagent-enabled').checked = r.enabled;
    $('newagent-port').value = r.port;
    $('newagent-host').value = r.host;
    $('newagent-limit').value = overview.storage.limit;
    $('newagent-days').value = overview.storage.keep_days;
    $('newagent-hold').value = overview.storage.hold_hours;
}

// --- Agents and machines ----------------------------------------------------------

const button = (act, id, label) =>
    `<button type="button" class="btn btn--quiet" data-act="${act}" data-id="${esc(id)}">${label}</button>`;

function agentRow(agent) {
    const actions = agent.state === 'pending'
        ? button('approve', agent.id, 'Approve') + button('forget', agent.id, 'Reject')
        : (agent.state === 'approved' ? button('revoke', agent.id, 'Revoke') : '') + button('forget', agent.id, 'Remove');
    const state = agent.state === 'pending' ? 'waiting for approval'
        : agent.state === 'revoked' ? 'revoked' : heard(agent.last_seen);
    return `
        <article class="na-row">
            <div class="na-row__main">
                <b>${esc(agent.name)}</b>
                <span class="na-row__meta">${esc(agent.platform)} · ${esc(agent.version)} · <code>${esc(agent.fingerprint)}</code> · ${esc(state)}</span>
            </div>
            ${actions}
        </article>`;
}

function machineRow(machine) {
    const parts = [
        machine.classic ? `Classic agent: ${heard(machine.classic_seen)}` : 'No classic agent',
        machine.agent_id ? `New agent: ${heard(machine.new_seen)}` : 'No new agent',
    ];
    const option = (value, label, off) =>
        `<option value="${value}"${machine.source === value ? ' selected' : ''}${off ? ' disabled' : ''}>${label}</option>`;
    return `
        <div class="na-row">
            <div class="na-row__main">
                <b>${esc(machine.name)}</b>
                <span class="na-row__meta">${esc(parts.join(' · '))}</span>
            </div>
            <div class="field">
                <select data-machine="${esc(machine.name)}" aria-label="Data source for ${esc(machine.name)}">
                    ${option('classic', 'Classic agent', false)}${option('new', machine.agent_id ? 'New agent' : 'New agent (approve it first)', !machine.agent_id)}
                </select>
            </div>
        </div>`;
}

function drawLists() {
    draw('newagent-agents', overview.agents.map(agentRow).join('')
        || '<p class="field__hint">No agent has asked to join yet.</p>');
    draw('newagent-machines', overview.machines.map(machineRow).join('')
        || '<p class="field__hint">No machine has reported yet.</p>');
    const usable = overview.machines.filter((m) => m.agent_id);
    draw('newagent-pick', usable.map((m) => `<option value="${esc(m.agent_id)}">${esc(m.name)}</option>`).join(''));
    $('newagent-picker').hidden = !usable.length;
    $('newagent-nopicker').hidden = !!usable.length;
    if (!usable.some((m) => m.agent_id === picked)) {
        picked = usable.length ? usable[0].agent_id : '';
        saved = [];
    }
    $('newagent-pick').value = picked;
    showMachine(picked);
}

// --- Choosing and seeing readings -------------------------------------------------

/** What to draw for one reading: its values, or for a running total its rate. */
function series(entry) {
    const points = entry.recent.filter((p) => typeof p[1] === 'number');
    if (entry.value_type !== 'counter') return points;
    return points.slice(1).map((p, i) => [p[0], (p[1] - points[i][1]) / ((p[0] - points[i][0]) / 1000)])
        .filter((p) => Number.isFinite(p[1]) && p[1] >= 0);
}

function spark(points) {
    if (points.length < 2) return '<span class="na-spark"></span>';
    const values = points.map((p) => p[1]);
    const low = Math.min(...values);
    const span = Math.max(...values) - low || 1;
    const start = points[0][0];
    const width = points[points.length - 1][0] - start || 1;
    const line = points.map(([ms, v]) =>
        `${((ms - start) / width * 118 + 1).toFixed(1)},${(26 - (v - low) / span * 24).toFixed(1)}`).join(' ');
    return `<svg class="na-spark" viewBox="0 0 120 28" aria-hidden="true"><polyline points="${line}"/></svg>`;
}

function savedRow(entry) {
    const last = entry.recent[entry.recent.length - 1];
    const value = (last || reading(entry.id) || [])[1];
    const drawnPoints = series(entry);
    const rate = entry.value_type === 'counter' && drawnPoints.length
        ? ` (up ${format(drawnPoints[drawnPoints.length - 1][1], entry.unit)} a second)` : '';
    const kept = (entry.count
        ? `${entry.count.toLocaleString()} saved since ${new Date(entry.first).toLocaleString([], { weekday: 'short', hour: '2-digit', minute: '2-digit' })}`
        : 'nothing saved yet')
        + (reads(entry.id) === false ? ' · the machine is not reading this now' : '');
    return `
        <article class="na-row">
            <div class="na-row__main">
                <b>${esc(entry.label || entry.id)}</b>
                <span class="na-row__meta">${esc(entry.device)} · ${esc(kept)}</span>
            </div>
            <span class="na-value">${esc(format(value, entry.unit))}${esc(rate)}</span>
            ${spark(drawnPoints)}
            <button type="button" class="link-btn link-btn--quiet" data-remove="${esc(entry.id)}">Remove</button>
        </article>`;
}

function drawSaved() {
    const limit = overview.storage.limit;
    const machine = overview.machines.find((m) => m.agent_id === picked);
    $('newagent-count').textContent = `${saved.length} of ${limit} chosen.`
        + (machine && machine.source !== 'new'
            ? ' Nothing is saved until this machine’s data source is the new agent.' : '')
        + (saved.length > limit ? ` Only the first ${limit} are saved.` : '');
    draw('newagent-chosen', saved.map(savedRow).join(''));
    setChosen(saved.map((s) => s.id), limit);
}

async function loadSaved() {
    if (!picked) return;
    const agent = picked;
    const reply = await getJson(`/api/agents-v2/${agent}/saved`);
    if (agent !== picked) return;
    saved = reply.readings;
    drawSaved();
}

/** A new overview from the server: draw it, and what is saved for the machine picked. */
async function show(next) {
    overview = next;
    drawReceiving();
    drawLists();
    statusLine($('newagent-keep-status'), overview.storage.error ? `Saving failed: ${overview.storage.error}` : '');
    if (picked) await loadSaved();
}

async function refresh() {
    await show(await getJson('/api/agents-v2'));
}

async function choose(ids) {
    try {
        await show(await send(`/api/agents-v2/${picked}/tracked`, 'PUT', { sensors: ids }));
        status('');
    } catch (err) {
        toast(err.message, { tone: 'crit' });
        redrawChoices();
    }
}

// --- Wiring -----------------------------------------------------------------------

async function act(name, id) {
    const agent = overview.agents.find((a) => a.id === id);
    const questions = {
        revoke: `Stop accepting reports from ${agent?.name}?`,
        forget: `Remove ${agent?.name}, with its chosen and saved readings?`,
    };
    if (questions[name] && !window.confirm(questions[name])) return;
    try {
        await show(await send(`/api/agents-v2/${id}${name === 'forget' ? '' : `/${name}`}`,
            name === 'forget' ? 'DELETE' : 'POST', {}));
        status('');
    } catch (err) {
        status(err.message);
    }
}

function wire() {
    $('newagent-form').addEventListener('submit', async (event) => {
        event.preventDefault();
        try {
            await show(await send('/api/agents-v2/settings', 'PUT', {
                enabled: $('newagent-enabled').checked,
                port: Number($('newagent-port').value),
                host: $('newagent-host').value.trim(),
            }));
            fillForms();
            status('');
            toast('Receiving saved', { tone: 'ok' });
        } catch (err) {
            status(err.message);
        }
    });
    $('newagent-copy').addEventListener('click', async () => {
        if (await copy($('newagent-command').textContent)) toast('Command copied', { tone: 'ok' });
    });
    $('newagent-agents').addEventListener('click', (event) => {
        const target = event.target.closest('[data-act]');
        if (target) act(target.dataset.act, target.dataset.id);
    });
    $('newagent-machines').addEventListener('change', async (event) => {
        const select = event.target.closest('[data-machine]');
        if (!select) return;
        try {
            await show(await send('/api/agents-v2/sources', 'PUT', { name: select.dataset.machine, source: select.value }));
            toast(`${select.dataset.machine} now uses the ${select.value} agent`, { tone: 'ok' });
        } catch (err) {
            toast(err.message, { tone: 'crit' });
            drawn.delete('newagent-machines');
            drawLists();
        }
    });
    $('newagent-pick').addEventListener('change', async () => {
        picked = $('newagent-pick').value;
        saved = [];
        showMachine(picked);
        await show(overview);
    });
    startPicker((sensor, on) => {
        const ids = saved.map((s) => s.id).filter((id) => id !== sensor);
        choose(on ? [...ids, sensor] : ids);
    });
    $('newagent-chosen').addEventListener('click', (event) => {
        const target = event.target.closest('[data-remove]');
        if (target) choose(saved.map((s) => s.id).filter((id) => id !== target.dataset.remove));
    });
    $('newagent-keep-form').addEventListener('submit', async (event) => {
        event.preventDefault();
        try {
            await show(await send('/api/agents-v2/storage', 'PUT', {
                limit: Number($('newagent-limit').value), keep_days: Number($('newagent-days').value),
                hold_hours: Number($('newagent-hold').value),
            }));
            toast('Saved', { tone: 'ok' });
        } catch (err) {
            statusLine($('newagent-keep-status'), err.message);
        }
    });
    $('newagent-delete').addEventListener('click', async () => {
        if (!picked || !window.confirm('Delete every saved reading of this machine? This cannot be undone.')) return;
        try {
            const reply = await send(`/api/agents-v2/${picked}/saved`, 'DELETE', {});
            toast(`${reply.deleted.toLocaleString()} saved readings deleted`, { tone: 'ok' });
            await loadSaved();
        } catch (err) {
            statusLine($('newagent-keep-status'), err.message);
        }
    });
}

export async function startAgentSettings() {
    wire();
    try {
        const first = await getJson('/api/agents-v2');
        overview = first;
        fillForms();
        await show(first);
    } catch (err) {
        console.error('New agent settings failed:', err);
        return;
    }
    setInterval(() => {
        if (document.hidden || !overview.receiving.enabled) return;
        refresh().catch(() => {});
        pollPicker().catch(() => {});
    }, REFRESH_MS);
}
