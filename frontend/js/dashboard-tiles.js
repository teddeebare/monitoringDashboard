/* The kinds of tile the Dashboard can hold, and the sizes they come in.

To add a kind, add an entry to TILE_TYPES. The page (dashboard-page.js) does the
rest: adding, naming, sizing, moving, saving and the side panel.

    label, icon, hint   how it is listed under "Add tile" and headed on the board
    draw(body, ctx)     fills the tile below its heading; ctx = { tile, size }.
                        Not called for a compact tile, which is its heading only.
    details(body, ctx)  fills the side panel opened by clicking the tile.
                        Leave it out for a tile with nothing more to show.

draw and details may return a function, called before the tile or panel is
thrown away: stop timers and listeners there. A tile keeps its own settings in
tile.options (plain JSON, saved with the layout). Write text with textContent,
or escape it (format.js): names come from other people's machines. */

export const SIZES = {
    compact: { label: 'Compact', icon: 'fa-compress', hint: 'Heading only' },
    normal:  { label: 'Normal', icon: 'fa-expand', hint: 'One column' },
    wide:    { label: 'Wide', icon: 'fa-left-right', hint: 'Two columns' },
    large:   { label: 'Large', icon: 'fa-maximize', hint: 'Two columns, taller' },
};

const line = (parent, className, text) => {
    const el = document.createElement('p');
    el.className = className;
    el.textContent = text;
    parent.append(el);
};

export const TILE_TYPES = {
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
