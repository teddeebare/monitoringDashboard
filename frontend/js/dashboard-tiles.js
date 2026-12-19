/* The kinds of tile the Overview can hold, and the sizes they come in.

To add a kind, add an entry to TILE_TYPES. The page (overview-board.js) does the
rest: adding, naming, sizing, moving, saving and the side panel.

    label, icon, hint   how it is listed under "Add tile" and headed on the board
    draw(body, ctx)     fills the tile below its heading; ctx = { tile, size, editing }.
                        Not called for a compact tile, which is its heading only.
    details(body, ctx)  fills the side panel opened by clicking the tile.
                        Leave it out for a tile with nothing more to show.
    part                the data-part of a piece of the page (index.html) this tile
                        shows. The piece keeps working wherever it is (devices.js
                        draws into it), so a kind needs no drawing code of its own.
                        Only one tile can hold a piece; it is listed under "Add tile"
                        until it is on the board.
    bare                a part with a heading of its own: no frame or name until the
                        Overview is being edited.
    option              {key, label, choices: [{value, label}]} a setting kept in
                        tile.options and chosen from a menu in edit mode;
                        apply(part, value) puts it into effect.
    heavy               a part too big to drag around: edit mode shows a note.

draw and details may return a function, called before the tile or panel is
thrown away: stop timers and listeners there. A tile keeps its own settings in
tile.options (plain JSON, saved with the layout). Write text with textContent,
or escape it (format.js): names come from other people's machines. */

export const SIZES = {
    compact: { label: 'Compact', icon: 'fa-compress', hint: 'Heading only' },
    normal:  { label: 'Normal', icon: 'fa-expand', hint: 'One column' },
    wide:    { label: 'Wide', icon: 'fa-left-right', hint: 'Two columns' },
    large:   { label: 'Large', icon: 'fa-maximize', hint: 'Two columns, taller' },
    full:    { label: 'Full width', icon: 'fa-arrows-left-right', hint: 'Every column' },
};

/** How wide a group's columns are: narrow fits a row of figures, wide a chart. */
export const WIDTHS = {
    narrow:  { label: 'Narrow columns', hint: 'Figures and small tiles' },
    regular: { label: 'Regular columns', hint: 'The usual' },
    wide:    { label: 'Wide columns', hint: 'Charts' },
};

const line = (parent, className, text) => {
    const el = document.createElement('p');
    el.className = className;
    el.textContent = text;
    parent.append(el);
};

/* --- The pieces of the page ---------------------------------------------- */

const store = () => document.getElementById('overview-parts');
const parts = new Map([...document.querySelectorAll('[data-part]')].map((el) => [el.dataset.part, el]));

/** Moves a piece of the page into the tile, and back when the tile goes. */
function claim(name, body) {
    const el = parts.get(name);
    if (!el) {
        line(body, 'dtile__note', 'This page has no such part.');
        return null;
    }
    if (el.parentElement !== store()) {
        line(body, 'dtile__note', 'Shown in another tile.');
        return null;
    }
    body.append(el);
    return () => store()?.append(el);
}

/** A kind whose tile is one piece of the page. */
function partKind(part, label, icon, hint, extra = {}) {
    return {
        label, icon, hint, part, bare: true,
        draw(body, { tile, editing }) {
            if (extra.heavy && editing) {
                line(body, 'dtile__note', `${label} appear here.`);
                return null;
            }
            const stop = claim(part, body);
            if (stop && extra.option) {
                const { key, choices, apply } = extra.option;
                const chosen = choices.find((c) => c.value === tile.options?.[key]) ?? choices[0];
                apply(parts.get(part), chosen.value);
            }
            return stop;
        },
        ...extra,
    };
}

export const TILE_TYPES = {
    nodes:   partKind('nodes', 'Nodes online', 'fa-signal', 'How many machines are reporting'),
    alerts:  partKind('alerts', 'Alerts', 'fa-triangle-exclamation', 'Open alerts, linking to the Alerts page'),
    power:   partKind('power', 'Lab power', 'fa-bolt', 'What the physical machines draw now'),
    cost:    partKind('cost', 'Monthly cost', 'fa-receipt', 'The electricity bill, estimated'),
    updates: partKind('updates', 'Pending updates', 'fa-circle-arrow-up', 'Operating system and container updates waiting'),
    range:   partKind('range', 'History range', 'fa-clock-rotate-left', 'The span every chart shows'),
    cpu:     partKind('cpu', 'CPU chart', 'fa-microchip', 'Load across the online machines'),
    memory:  partKind('memory', 'Memory chart', 'fa-memory', 'Memory in use across the online machines'),
    network: partKind('network', 'Network chart', 'fa-arrows-up-down', 'Traffic across the online machines'),
    'power-draw': partKind('power-draw', 'Power draw chart', 'fa-bolt', 'Watts over time, physical machines only'),
    devices: partKind('devices', 'Devices', 'fa-server', 'A card for each machine, with search', {
        heavy: true,
        option: {
            key: 'status',
            label: 'Show',
            choices: [
                { value: 'all', label: 'All devices', icon: 'fa-server' },
                { value: 'online', label: 'Online only', icon: 'fa-circle-check' },
                { value: 'offline', label: 'Offline only', icon: 'fa-circle-xmark' },
            ],
            apply(part, value) {
                const select = part.querySelector('#device-filter');
                if (!select || select.value === value) return;
                select.value = value;
                select.dispatchEvent(new Event('change', { bubbles: true }));
            },
        },
    }),
    blank: {
        label: 'Blank tile',
        icon: 'fa-square',
        hint: 'A placeholder to plan the layout with',
        draw(body, { size }) {
            line(body, 'dtile__note', `${SIZES[size].label}: ${SIZES[size].hint.toLowerCase()}`);
        },
        details(body) {
            line(body, 'dtile__note', 'A tile’s full details appear in this panel.');
        },
    },
};

/** For a tile saved by a newer version: shown, kept, and movable. */
export const UNKNOWN_TYPE = {
    label: 'Unknown tile',
    icon: 'fa-circle-question',
    draw(body, { tile }) {
        line(body, 'dtile__note', `This version has no “${tile.type}” tile. It is kept as it is.`);
    },
};

export const typeOf = (tile) => (Object.hasOwn(TILE_TYPES, tile.type) ? TILE_TYPES[tile.type] : UNKNOWN_TYPE);

/* --- What the Overview shows until someone saves a layout ----------------- */

const tile = (type, size = 'normal') => ({ id: `d-${type}`, type, size, title: '', options: {} });

/** The page as it came: figures, charts, then the machines. */
export const DEFAULT_LAYOUT = [
    { id: 'g-fleet', name: 'Fleet', width: 'narrow',
      tiles: [tile('nodes'), tile('alerts'), tile('power'), tile('cost'), tile('updates')] },
    { id: 'g-history', name: 'Charts', width: 'wide',
      tiles: [tile('range', 'full'), tile('cpu'), tile('memory'), tile('network'), tile('power-draw', 'full')] },
    { id: 'g-devices', name: 'Machines', width: 'regular', tiles: [tile('devices', 'full')] },
];
