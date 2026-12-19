/* The Overview's board: named groups of tiles that each person's screen lays out
for itself. The tiles are the parts of the page (dashboard-tiles.js). Admins
change the board in edit mode and save the whole layout at once
(backend/api_dashboard.py). Until one is saved the default layout is shown.
Which groups are folded away is this browser's own. */

import { getJson } from './api.js';
import { send, statusLine } from './settings-form.js';
import { isAdmin } from './role.js';
import { toast } from './toast.js';
import { esc } from './format.js';
import { SIZES, WIDTHS, TILE_TYPES, DEFAULT_LAYOUT, typeOf } from './dashboard-tiles.js';

const $ = (id) => document.getElementById(id);
const board = $('dash-board');
const FOLDED = 'dashboardFolded';

let saved = { revision: 0, groups: [] };
let draft = null;            // the groups being edited; null outside edit mode
let folded = readFolded();
let cleanups = [];           // stop functions of the tiles on screen
let dragging = null;
let suppressClick = false;

// Revision 0 is a layout nobody has saved: the page as it came.
const shown = () => (saved.revision === 0 ? DEFAULT_LAYOUT : saved.groups);
const groups = () => draft ?? shown();
const newId = (prefix) => `${prefix}-${Math.random().toString(36).slice(2, 10)}`;
const isDirty = () => draft !== null && JSON.stringify(draft) !== JSON.stringify(shown());
const nameOf = (tile) => tile.title || typeOf(tile).label;

function readFolded() {
    try {
        return new Set(JSON.parse(localStorage.getItem(FOLDED) || '[]'));
    } catch {
        return new Set();
    }
}

function fold(id) {
    if (!folded.delete(id)) folded.add(id);
    try {
        localStorage.setItem(FOLDED, JSON.stringify([...folded]));
    } catch {
        // Storage blocked: folding lasts until the page reloads.
    }
    render();
    board.querySelector(`.dgroup[data-id="${id}"] [data-do="fold"]`)?.focus();
}

/* --- Drawing ------------------------------------------------------------- */

const iconButton = (what, glyph, title, extra = '') =>
    `<button type="button" class="icon-btn" data-do="${what}" title="${title}" aria-label="${title}"${extra}><i class="fa-solid ${glyph}"></i></button>`;

function tileElement(tile) {
    const type = typeOf(tile);
    const editing = draft !== null;
    const el = document.createElement('article');
    el.className = 'dtile';
    el.dataset.id = tile.id;
    el.dataset.size = tile.size;
    // A part with a heading of its own shows no frame or name of the tile's.
    const bare = type.bare && !editing && tile.size !== 'compact';
    if (bare) el.classList.add('dtile--bare');
    const name = editing && !type.bare
        ? `<input class="dtile__input" type="text" data-field="title" value="${esc(tile.title)}" maxlength="60"
                  placeholder="${esc(type.label)}" aria-label="Tile name">`
        : `<span class="dtile__name">${esc(type.bare ? type.label : nameOf(tile))}</span>`;
    const tools = !editing ? '' : `<span class="dtile__tools">
        ${type.option ? iconButton('option', 'fa-gear', `${type.option.label}`, ' aria-haspopup="menu"') : ''}
        ${iconButton('size', SIZES[tile.size].icon, `Tile size: ${SIZES[tile.size].label}`, ' aria-haspopup="menu"')}
        ${iconButton('grip', 'fa-grip-vertical', 'Drag to move (or focus and use the arrow keys)')}
        ${iconButton('remove-tile', 'fa-trash-can', 'Remove tile')}
    </span>`;
    if (!bare) {
        el.innerHTML = `<div class="dtile__head"><span class="dtile__icon"><i class="fa-solid ${type.icon}"></i></span>${name}${tools}</div>`;
    }
    if (tile.size !== 'compact') {
        const body = document.createElement('div');
        body.className = 'dtile__body';
        el.append(body);
        const stop = type.draw(body, { tile, size: tile.size, editing });
        if (stop) cleanups.push(stop);
    }
    if (!editing && type.details) {
        el.classList.add('is-openable');
        el.tabIndex = 0;
        el.setAttribute('role', 'button');
        el.setAttribute('aria-label', `${nameOf(tile)}: show details`);
    }
    return el;
}

function groupElement(group, i) {
    const editing = draft !== null;
    // Folded groups open while editing, so tiles can be dropped into them.
    const open = editing || !folded.has(group.id);
    const el = document.createElement('section');
    el.className = 'dgroup';
    el.dataset.id = group.id;
    const name = editing
        ? `<input class="dgroup__input" type="text" data-field="name" value="${esc(group.name)}" maxlength="40"
                  placeholder="Group name" aria-label="Group name">`
        : `<h2 class="service-group__title">${esc(group.name)}</h2>`;
    const lead = editing ? '' : iconButton('fold', open ? 'fa-chevron-down' : 'fa-chevron-right',
        `${open ? 'Fold' : 'Open'} ${esc(group.name)}`, ` aria-expanded="${open}"`);
    const width = group.width ?? 'regular';
    const tools = !editing ? '' : `<span class="dgroup__tools">
        <button type="button" class="btn btn--quiet" data-do="add-tile" aria-haspopup="menu"><i class="fa-solid fa-plus"></i> Add tile</button>
        ${iconButton('width', 'fa-table-columns', `Column width: ${WIDTHS[width]?.label ?? width}`, ' aria-haspopup="menu"')}
        ${iconButton('group-up', 'fa-arrow-up', 'Move group up', i === 0 ? ' disabled' : '')}
        ${iconButton('group-down', 'fa-arrow-down', 'Move group down', i === groups().length - 1 ? ' disabled' : '')}
        ${iconButton('remove-group', 'fa-trash-can', 'Remove group')}
    </span>`;
    el.innerHTML = `<div class="dgroup__head">${lead}${name}
        <span class="service-group__count">${group.tiles.length}</span><span class="service-group__rule"></span>${tools}</div>`;
    const grid = document.createElement('div');
    grid.className = 'dgroup__grid';
    grid.dataset.width = width;
    grid.hidden = !open;
    grid.append(...group.tiles.map(tileElement));
    if (editing && !group.tiles.length) {
        grid.innerHTML = '<p class="dgroup__empty">No tiles yet. Add one, or drag one here.</p>';
    }
    el.append(grid);
    return el;
}

function render() {
    closeMenu();
    cleanups.splice(0).forEach((stop) => stop());
    board.replaceChildren(...groups().map(groupElement));
    $('dash-empty').hidden = groups().length > 0;
    $('dash-edit').hidden = draft !== null;
    for (const id of ['dash-add-group', 'dash-reset', 'dash-cancel', 'dash-save']) $(id).hidden = draft === null;
}

/* --- Editing ------------------------------------------------------------- */

const groupOf = (el) => draft.find((g) => g.id === el.closest('.dgroup').dataset.id);
const tileIn = (group, el) => group.tiles.find((t) => t.id === el.closest('.dtile').dataset.id);
const focusOn = (selector) => board.querySelector(selector)?.focus();

function startEditing() {
    draft = structuredClone(shown());
    statusLine($('dash-status'), '');
    render();
}

function startAgain() {
    if (!window.confirm('Replace the groups being edited with the default Overview?')) return;
    draft = structuredClone(DEFAULT_LAYOUT);
    render();
}

function cancel() {
    if (isDirty() && !window.confirm('Throw away the changes to the dashboard?')) return;
    draft = null;
    statusLine($('dash-status'), '');
    render();
    load();   // someone else may have saved in the meantime
}

async function save() {
    const unnamed = draft.find((g) => !g.name.trim());
    if (unnamed) {
        statusLine($('dash-status'), 'Every group needs a name.');
        focusOn(`.dgroup[data-id="${unnamed.id}"] .dgroup__input`);
        return;
    }
    $('dash-save').disabled = true;
    try {
        saved = await send('/api/dashboard', 'PUT', { revision: saved.revision, groups: draft });
        draft = null;
        statusLine($('dash-status'), '');
        render();
        toast('Dashboard saved', { tone: 'ok' });
    } catch (err) {
        statusLine($('dash-status'), err.message);
    } finally {
        $('dash-save').disabled = false;
    }
}

function addGroup() {
    const group = { id: newId('g'), name: '', width: 'regular', tiles: [] };
    draft.push(group);
    render();
    focusOn(`.dgroup[data-id="${group.id}"] .dgroup__input`);
}

function addTile(group, kind) {
    const tile = { id: newId('t'), type: kind, size: 'normal', title: '', options: {} };
    group.tiles.push(tile);
    render();
    focusOn(`.dtile[data-id="${tile.id}"] .dtile__input`);
}

function act(button) {
    const what = button.dataset.do;
    if (what === 'fold') return fold(button.closest('.dgroup').dataset.id);
    if (!draft) return;
    const group = groupOf(button);
    const at = draft.indexOf(group);
    if (what === 'add-tile') {
        // A piece of the page can be in one tile only.
        const placed = new Set(draft.flatMap((g) => g.tiles).map((t) => typeOf(t).part).filter(Boolean));
        openMenu(button, Object.entries(TILE_TYPES).filter(([, t]) => !placed.has(t.part))
            .map(([key, t]) => ({ key, ...t })), (kind) => addTile(group, kind));
    } else if (what === 'group-up' || what === 'group-down') {
        const to = what === 'group-up' ? at - 1 : at + 1;
        [draft[at], draft[to]] = [draft[to], draft[at]];
        render();
        focusOn(`.dgroup[data-id="${group.id}"] [data-do="${what}"]:not(:disabled), .dgroup[data-id="${group.id}"] .dgroup__input`);
    } else if (what === 'remove-group') {
        const n = group.tiles.length;
        if (n && !window.confirm(`Remove "${group.name || 'this group'}" and its ${n} tile${n === 1 ? '' : 's'}?`)) return;
        draft.splice(at, 1);
        render();
    } else if (what === 'remove-tile') {
        group.tiles.splice(group.tiles.indexOf(tileIn(group, button)), 1);
        render();
    } else if (what === 'width') {
        const now = group.width ?? 'regular';
        openMenu(button, Object.entries(WIDTHS).map(([key, w]) => ({ key, icon: 'fa-table-columns', ...w, checked: key === now })),
            (width) => {
                group.width = width;
                render();
                focusOn(`.dgroup[data-id="${group.id}"] [data-do="width"]`);
            });
    } else if (what === 'option') {
        const tile = tileIn(group, button);
        const { key, choices, label } = typeOf(tile).option;
        const now = tile.options?.[key] ?? choices[0].value;
        openMenu(button, choices.map((c) => ({ key: c.value, label: c.label, icon: c.icon, hint: label, checked: c.value === now })),
            (value) => {
                tile.options = { ...tile.options, [key]: value };
                render();
                focusOn(`.dtile[data-id="${tile.id}"] [data-do="option"]`);
            });
    } else if (what === 'size') {
        const tile = tileIn(group, button);
        openMenu(button, Object.entries(SIZES).map(([key, s]) => ({ key, ...s, checked: key === tile.size })),
            (size) => {
                tile.size = size;
                render();
                focusOn(`.dtile[data-id="${tile.id}"] [data-do="size"]`);
            });
    }
}

/* --- The menu under a button (sizes, kinds of tile); one open at a time -- */

let menu = null;

function closeMenu(focusButton = false) {
    if (!menu) return;
    const { el, button } = menu;
    menu = null;
    el.remove();
    button.setAttribute('aria-expanded', 'false');
    if (focusButton) button.focus();
}

function openMenu(button, items, pick) {
    const again = menu?.button === button;
    closeMenu();
    if (again) return;
    const el = document.createElement('div');
    el.className = 'size-menu';
    el.setAttribute('role', 'menu');
    el.innerHTML = items.map((item) => `
        <button type="button" role="menuitem${item.checked === undefined ? '' : 'radio'}" data-key="${item.key}"
                ${item.checked === undefined ? '' : `aria-checked="${item.checked}"`}>
            <i class="fa-solid ${item.icon}"></i><span><b>${item.label}</b><small>${item.hint}</small></span>
        </button>`).join('');
    el.addEventListener('click', (event) => {
        event.stopPropagation();
        const choice = event.target.closest('button[data-key]');
        if (!choice) return;
        closeMenu();
        pick(choice.dataset.key);
    });
    el.addEventListener('keydown', (event) => {
        const all = [...el.querySelectorAll('button')];
        const at = all.indexOf(document.activeElement);
        if (event.key === 'Escape') closeMenu(true);
        else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
            event.preventDefault();
            all[(at + (event.key === 'ArrowDown' ? 1 : all.length - 1)) % all.length].focus();
        }
    });
    // Fixed to the window, so nothing can clip it; kept inside it on a phone.
    document.body.append(el);
    const box = button.getBoundingClientRect();
    const left = Math.min(box.right - el.offsetWidth, window.innerWidth - el.offsetWidth - 8);
    el.style.top = `${box.bottom + 6}px`;
    el.style.left = `${Math.max(8, left)}px`;
    button.setAttribute('aria-expanded', 'true');
    menu = { el, button };
    (el.querySelector('[aria-checked="true"]') || el.querySelector('button')).focus();
}

/* --- Moving tiles --------------------------------------------------------- */

/** The draft in the order the tiles now sit on screen. */
function takeOrder() {
    const byId = new Map(draft.flatMap((g) => g.tiles).map((t) => [t.id, t]));
    for (const section of board.querySelectorAll('.dgroup')) {
        const group = draft.find((g) => g.id === section.dataset.id);
        group.tiles = [...section.querySelectorAll('.dtile')].map((el) => byId.get(el.dataset.id));
    }
}

/* The tile itself moves through the board, so it reflows live under the
   pointer. Pointer events rather than HTML drag and drop, so touch works. */
function startDrag(event, el) {
    if (event.button !== 0) return;
    event.preventDefault();
    const id = event.pointerId;
    dragging = { el, x: event.clientX, y: event.clientY, last: null };
    el.classList.add('is-dragging');
    document.body.classList.add('is-arranging');

    // Listened for on the window: moving the tile detaches the grip, which
    // drops any pointer capture it held.
    const move = (e) => {
        if (e.pointerId !== id) return;
        dragging.x = e.clientX;
        dragging.y = e.clientY;
        dragOver();
    };
    const end = (e) => {
        if (e.pointerId !== id) return;
        window.removeEventListener('pointermove', move);
        window.removeEventListener('pointerup', end);
        window.removeEventListener('pointercancel', end);
        document.body.classList.remove('is-arranging');
        dragging = null;
        takeOrder();
        render();
        suppressClick = true;
        setTimeout(() => { suppressClick = false; }, 0);
    };
    window.addEventListener('pointermove', move);
    window.addEventListener('pointerup', end);
    window.addEventListener('pointercancel', end);
    requestAnimationFrame(autoScroll);
}

function dragOver() {
    const { el, x, y } = dragging;
    const under = document.elementFromPoint(x, y);
    const over = under?.closest('.dtile');
    if (over === el) return;
    if (over) {
        const rect = over.getBoundingClientRect();
        const before = x < rect.left + rect.width / 2;
        // Moving shifts the tiles; without this a pair can swap back and forth.
        const key = `${over.dataset.id}:${before}`;
        if (dragging.last === key) return;
        dragging.last = key;
        over.parentElement.insertBefore(el, before ? over : over.nextSibling);
        return;
    }
    const grid = under?.closest('.dgroup')?.querySelector('.dgroup__grid');
    if (grid && !grid.contains(el)) {
        grid.querySelector('.dgroup__empty')?.remove();
        grid.append(el);
        dragging.last = null;
    }
}

function autoScroll() {
    if (!dragging) return;
    const edge = 72;
    const step = dragging.y < edge ? -14 : dragging.y > window.innerHeight - edge ? 14 : 0;
    if (step) {
        window.scrollBy(0, step);
        dragOver();
    }
    requestAnimationFrame(autoScroll);
}

/** Arrow keys on the grip move its tile one place, on into the next group. */
function nudge(event, grip) {
    const back = event.key === 'ArrowLeft' || event.key === 'ArrowUp';
    if (!back && event.key !== 'ArrowRight' && event.key !== 'ArrowDown') return;
    event.preventDefault();
    const group = groupOf(grip);
    const tile = tileIn(group, grip);
    const i = group.tiles.indexOf(tile);
    const j = back ? i - 1 : i + 1;
    if (j >= 0 && j < group.tiles.length) {
        group.tiles.splice(i, 1);
        group.tiles.splice(j, 0, tile);
    } else {
        const next = draft[draft.indexOf(group) + (back ? -1 : 1)];
        if (!next) return;
        group.tiles.splice(i, 1);
        next.tiles.splice(back ? next.tiles.length : 0, 0, tile);
    }
    render();
    focusOn(`.dtile[data-id="${tile.id}"] [data-do="grip"]`);
}

/* --- The side panel ------------------------------------------------------ */

const drawer = $('tile-drawer');
let drawerStop = null;
let openedFrom = null;

function openDrawer(el) {
    const group = shown().find((g) => g.id === el.closest('.dgroup').dataset.id);
    const tile = group.tiles.find((t) => t.id === el.dataset.id);
    const body = $('tile-drawer-body');
    body.replaceChildren();
    $('tile-drawer-name').textContent = nameOf(tile);
    $('tile-drawer-sub').textContent = group.name;
    drawerStop = typeOf(tile).details(body, { tile }) || null;
    openedFrom = el;
    drawer.classList.add('is-open');
    drawer.setAttribute('aria-hidden', 'false');
    $('tile-drawer-close').focus();
}

function closeDrawer() {
    if (!drawer.classList.contains('is-open')) return;
    drawerStop?.();
    drawerStop = null;
    drawer.classList.remove('is-open');
    drawer.setAttribute('aria-hidden', 'true');
    openedFrom?.focus();
}

/* --- Wiring --------------------------------------------------------------- */

function wire() {
    $('dash-edit').addEventListener('click', startEditing);
    $('dash-add-group').addEventListener('click', addGroup);
    $('dash-reset').addEventListener('click', startAgain);
    $('dash-cancel').addEventListener('click', cancel);
    $('dash-save').addEventListener('click', save);

    board.addEventListener('click', (event) => {
        const button = event.target.closest('button[data-do]');
        if (button) {
            event.stopPropagation();   // or the click closes the menu it opens
            act(button);
            return;
        }
        const tile = event.target.closest('.dtile.is-openable');
        if (tile) openDrawer(tile);
    });
    board.addEventListener('input', (event) => {
        const field = event.target.dataset.field;
        if (!field) return;
        const group = groupOf(event.target);
        (field === 'name' ? group : tileIn(group, event.target))[field] = event.target.value;
    });
    board.addEventListener('pointerdown', (event) => {
        const grip = event.target.closest('button[data-do="grip"]');
        if (grip) startDrag(event, grip.closest('.dtile'));
    });
    board.addEventListener('keydown', (event) => {
        const grip = event.target.closest('button[data-do="grip"]');
        if (grip) return nudge(event, grip);
        if ((event.key === 'Enter' || event.key === ' ') && event.target.matches('.dtile.is-openable')) {
            event.preventDefault();
            openDrawer(event.target);
        }
    });

    $('tile-drawer-close').addEventListener('click', closeDrawer);
    drawer.querySelector('.drawer__scrim').addEventListener('click', closeDrawer);
    document.addEventListener('keydown', (event) => {
        if (event.key === 'Escape') closeDrawer();
    });
    document.addEventListener('click', () => closeMenu());
    window.addEventListener('resize', () => closeMenu());
    window.addEventListener('scroll', () => closeMenu(), { passive: true });
    window.addEventListener('click', (event) => {
        if (!suppressClick) return;
        event.stopPropagation();
        event.preventDefault();
    }, true);
    window.addEventListener('beforeunload', (event) => {
        if (isDirty()) event.preventDefault();
    });
}

async function load() {
    try {
        const layout = await getJson('/api/dashboard');
        if (draft) return;   // editing started meanwhile: keep what it started from
        saved = layout;
        $('dash-edit').disabled = false;
        render();
    } catch (err) {
        // Saving now would replace a layout that was never seen.
        $('dash-edit').disabled = true;
        render();   // the page still shows its machines, in the default order
        statusLine($('dash-status'), `The dashboard could not be loaded (${err.message}).`);
    }
}

/** Called by the page's script (devices.js) once the shell is up and the person signed in. */
export async function mountBoard() {
    wire();
    if (!isAdmin()) $('dash-empty-sub').textContent = 'An admin has not set it up yet.';
    await load();
    // The menu's Devices link: the board was empty when the browser looked for it.
    if (location.hash) document.getElementById(location.hash.slice(1))?.scrollIntoView();
}
