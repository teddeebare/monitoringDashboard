/* The second step (server: backend/lock.py): a phone code before changes.
   The top bar's padlock shows the state. A request the server refuses as locked
   asks for the code here and is then sent again (api.js). Using the page keeps
   it unlocked; left alone, it locks by itself.

   Pages that show something secret listen for LOCK_CHANGED and fetch it again,
   so it leaves the screen when the lock closes. */

import { api, getJson, lockGate, token } from './api.js';
import { isAdmin } from './role.js';

export const LOCK_CHANGED = 'wyrmwatch:lockchange';

const TOUCH_EVERY = 15000;    // ms; use of the page is reported at most this often
const REFRESH_EVERY = 30000;  // ms; another tab may have locked or unlocked

let state = null;     // the server's answer: {enrolled, unlocked, seconds_left, ...}
let until = 0;        // when the unlock ends, on this browser's clock
let lastTouch = 0;
let expiryTimer = null;
let asking = null;    // the open dialog's promise, shared by everyone waiting
let button = null;

export const lockState = () => state;
const unlocked = () => Boolean(state?.enrolled) && Date.now() < until;

/** Take the server's word for the state and redraw. */
export function applyLock(next) {
    const before = state && unlocked();
    const first = !state;
    state = next;
    until = Date.now() + next.seconds_left * 1000;
    clearTimeout(expiryTimer);
    if (unlocked()) expiryTimer = setTimeout(refresh, next.seconds_left * 1000 + 500);
    draw();
    if (!first && before !== unlocked()) window.dispatchEvent(new CustomEvent(LOCK_CHANGED));
}

async function refresh() {
    try {
        applyLock(await getJson('/api/lock'));
    } catch {
        // A server without this yet, or signed out: nothing to show.
    }
}

function draw() {
    if (!button) return;
    button.hidden = !state.enrolled && !isAdmin();
    const open = unlocked();
    const label = !state.enrolled ? 'Changes are not locked. Set up a phone code in Settings.'
        : open ? 'Unlocked for changes. Click to lock now.' : 'Locked. Click to unlock.';
    button.title = label;
    button.setAttribute('aria-label', label);
    button.classList.toggle('is-on', open);
    button.classList.toggle('is-unset', !state.enrolled);
    button.querySelector('i').className = `fa-solid ${state.enrolled && !open ? 'fa-lock' : 'fa-lock-open'}`;
}

async function post(path, body) {
    const response = await api(path, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body || {}),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || `the server answered ${response.status}`);
    return data;
}

/** The unlock dialog; resolves true once unlocked, false if cancelled. */
export function askForCode() {
    asking ??= new Promise((resolve) => {
        const root = document.createElement('div');
        root.className = 'auth auth--dialog auth--lock is-open';
        root.setAttribute('role', 'dialog');
        root.setAttribute('aria-modal', 'true');
        root.setAttribute('aria-labelledby', 'lock-ask-title');
        root.innerHTML = `
            <div class="auth__card">
                <div class="auth__mark"><i class="fa-solid fa-lock"></i></div>
                <h1 class="auth__title" id="lock-ask-title">Unlock to make changes</h1>
                <p class="auth__sub">Enter the 6-digit code for Wyrmwatch from your authenticator app.</p>
                <form class="auth__form" autocomplete="off">
                    <div class="field">
                        <label for="lock-code">Code</label>
                        <input type="text" id="lock-code" inputmode="numeric" autocomplete="one-time-code"
                               maxlength="7" required data-lpignore="true" data-1p-ignore>
                    </div>
                    <p class="auth__error" role="alert"></p>
                    <button type="submit" class="btn">Unlock</button>
                    <button type="button" class="btn btn--quiet" data-cancel>Cancel</button>
                </form>
            </div>`;
        const opener = document.activeElement;
        const input = root.querySelector('input');
        const error = root.querySelector('.auth__error');

        const close = (result) => {
            root.remove();
            asking = null;
            opener?.focus?.();
            resolve(result);
        };
        root.querySelector('[data-cancel]').addEventListener('click', () => close(false));
        root.addEventListener('keydown', (event) => {
            event.stopPropagation();   // Escape here must not also close what is underneath
            if (event.key === 'Escape') close(false);
        });
        root.querySelector('form').addEventListener('submit', async (event) => {
            event.preventDefault();
            try {
                applyLock(await post('/api/lock/unlock', { code: input.value }));
                close(true);
            } catch (err) {
                error.textContent = err.message;
                input.select();
            }
        });
        document.body.append(root);
        input.focus();
    });
    return asking;
}

/** For requests that do not go through api(): true when a change may go ahead. */
export async function ensureUnlocked() {
    await refresh();
    return !state?.enrolled || unlocked() || askForCode();
}

async function used() {
    if (!unlocked() || Date.now() - lastTouch < TOUCH_EVERY) return;
    lastTouch = Date.now();
    try {
        applyLock(await post('/api/lock/touch'));
    } catch {
        // Not reported: the lock closes on time, which is the safe side.
    }
}

async function onClick() {
    if (!state.enrolled) {
        window.location.href = 'settings.html#lock';
    } else if (unlocked()) {
        applyLock(await post('/api/lock/now'));
    } else {
        await askForCode();
    }
}

/** Adds the padlock to the top bar (shell.js). */
export function mountLock() {
    if (!token.get()) return;
    const logout = document.getElementById('logout-btn');
    if (!logout) return;
    button = document.createElement('button');
    button.type = 'button';
    button.className = 'icon-btn lock-btn';
    button.id = 'lock-btn';
    button.hidden = true;
    button.innerHTML = '<i class="fa-solid fa-lock"></i>';
    button.addEventListener('click', onClick);
    logout.before(button);

    lockGate.ask = askForCode;
    for (const event of ['pointerdown', 'pointermove', 'keydown', 'wheel', 'touchstart']) {
        document.addEventListener(event, used, { passive: true, capture: true });
    }
    refresh();
    setInterval(refresh, REFRESH_EVERY);
}
