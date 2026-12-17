/* Settings → Plex and Jellyfin: where each is, its token or API key (never sent
   back), who sees what is playing, and libraries left out of Recently added.
   Server: backend/api_plex.py and backend/api_media.py. */

import { getJson } from './api.js';
import { toast } from './toast.js';
import { esc } from './format.js';
import { send, statusLine } from './settings-form.js';

const $ = (id) => document.getElementById(id);

function startSettings(id, name) {
    const status = (message, ok) => statusLine($(`${id}-form-status`), message, ok);
    let hidden = [];

    function libraries(list) {
        $(`${id}-libraries-field`).hidden = !list.length;
        $(`${id}-libraries`).innerHTML = list.map((lib) => `<label class="check">
            <input type="checkbox" value="${esc(lib.id)}"${hidden.includes(lib.id) ? ' checked' : ''}>
            <span>${esc(lib.name)}</span></label>`).join('');
    }

    function fill(s) {
        $(`${id}-enabled`).checked = s.enabled;
        $(`${id}-url`).value = s.url;
        $(`${id}-key`).value = '';
        $(`${id}-key-hint`).hidden = !s.has_key;
        $(`${id}-show`).value = s.show;
        hidden = s.hidden_libraries;
        libraries(s.libraries || []);
    }

    function typed() {
        const body = { url: $(`${id}-url`).value.trim() };
        const key = $(`${id}-key`).value.trim();
        if (key) body.key = key;
        return body;
    }

    $(`${id}-test`).addEventListener('click', async () => {
        status('Testing…', true);
        try {
            const r = await send(`/api/${id}/test`, 'POST', typed());
            status(`Connected to ${r.server || name} (${r.version}): ${r.libraries.length} libraries, `
                + `${r.playing} playing now.`, true);
            libraries(r.libraries);
        } catch (err) {
            status(err.message);
        }
    });
    $(`${id}-form`).addEventListener('submit', async (event) => {
        event.preventDefault();
        const left = [...$(`${id}-libraries`).querySelectorAll('input:checked')].map((i) => i.value);
        try {
            fill(await send(`/api/settings/${id}`, 'PUT', {
                ...typed(), enabled: $(`${id}-enabled`).checked, show: $(`${id}-show`).value,
                hidden_libraries: left,
            }));
        } catch (err) {
            status(err.message);
            return;
        }
        status('');
        toast(`${name} settings saved`, { tone: 'ok' });
    });
    getJson(`/api/settings/${id}`).then(fill)
        .catch((err) => console.error(`${name} settings request failed:`, err));
}

export const startJellyfinSettings = () => startSettings('jellyfin', 'Jellyfin');
export const startPlexSettings = () => startSettings('plex', 'Plex');
