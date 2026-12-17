/* Thin transport layer: token storage plus a fetch that carries the session. */

const TOKEN_KEY = 'auth_token';

// Older versions kept the agent key in localStorage; it is now fetched only
// when copied, so drop any copy left behind.
localStorage.removeItem('agent_auth_key');

export const token = {
    get:   () => localStorage.getItem(TOKEN_KEY),
    set:   (value) => localStorage.setItem(TOKEN_KEY, value),
    clear: () => localStorage.removeItem(TOKEN_KEY),
};

/** Raised when the server rejects the session, so callers can bail out. */
export class Unauthorized extends Error {}

const base = window.location.origin;

/** Set by lock.js: asks for the phone code; resolves true once unlocked. */
export const lockGate = { ask: null };

/** Fetch with the bearer token attached; throws Unauthorized on a 401. A change
    refused as locked (423) asks for the phone code, then is sent again. */
export async function api(path, options = {}) {
    const current = token.get();
    const headers = { ...(options.headers || {}) };
    if (current) headers.Authorization = `Bearer ${current}`;

    let response = await fetch(`${base}${path}`, { ...options, headers });
    if (response.status === 423 && lockGate.ask && await lockGate.ask()) {
        response = await fetch(`${base}${path}`, { ...options, headers });
    }
    if (response.status === 401) throw new Unauthorized('Session rejected');
    // Connecting an app can add it to the Services list (backend/autoservices.py).
    if (response.ok && options.method === 'PUT' && path.startsWith('/api/settings/')) {
        window.dispatchEvent(new Event('settings-saved'));
    }
    return response;
}

/** Unauthenticated POST used by login and first-run registration. */
export async function postJson(path, body) {
    return fetch(`${base}${path}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
    });
}

export async function getJson(path) {
    const response = await api(path);
    if (!response.ok) throw new Error(`${path} responded ${response.status}`);
    return response.json();
}

/**
 * URL to open the event stream with. EventSource cannot send headers, so it
 * carries a single-use ticket that expires in seconds rather than the session
 * token, which would otherwise sit in proxy access logs for as long as it lasts.
 */
export async function streamUrl() {
    const response = await api('/api/stream/ticket', { method: 'POST' });
    if (!response.ok) throw new Error(`Stream ticket responded ${response.status}`);
    const { ticket } = await response.json();
    return `${base}/api/stream?ticket=${encodeURIComponent(ticket)}`;
}
