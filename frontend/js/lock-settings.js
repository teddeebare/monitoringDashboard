/* Settings → Sign-in and lock: set up, move or turn off the phone code, and set
   how long a sign-in and an unlock last. Server: backend/api_lock.py. */

import { getJson } from './api.js';
import { toast } from './toast.js';
import { send, statusLine } from './settings-form.js';
import { applyLock, lockState, LOCK_CHANGED } from './lock.js';

const $ = (id) => document.getElementById(id);

function show(state) {
    $('lock-status').dataset.tone = state.enrolled ? 'ok' : 'warn';
    $('lock-status').textContent = state.enrolled
        ? 'Phone code on: changing or deleting anything needs it.'
        : 'Phone code off: any signed-in browser can change and delete things.';
    $('lock-setup').textContent = state.enrolled ? 'Move to a new phone' : 'Set up phone code';
    $('lock-off').hidden = !state.enrolled;
    // Leave a number alone while it is being typed.
    for (const [id, value] of [['lock-idle', state.idle_minutes], ['lock-days', state.signin_days]]) {
        if (document.activeElement !== $(id)) $(id).value = value;
    }
}

function update(state) {
    applyLock(state);
    show(state);
}

function showKey(setup) {
    $('lock-account').textContent = setup.account;
    $('lock-secret').textContent = setup.secret.match(/.{1,4}/g).join(' ');
    $('lock-uri').href = setup.uri;
    $('lock-qr').hidden = !setup.qr;
    if (setup.qr) $('lock-qr').src = setup.qr;
    $('lock-confirm-form').hidden = false;
    $('lock-confirm-code').value = '';
    $('lock-confirm-code').focus();
}

function hideKey() {
    $('lock-confirm-form').hidden = true;
    $('lock-secret').textContent = '';
    $('lock-uri').removeAttribute('href');
    $('lock-qr').removeAttribute('src');
    $('lock-qr').hidden = true;
}

export function startLockSettings() {
    const status = (message, ok) => statusLine($('lock-form-status'), message, ok);
    const password = $('lock-password');

    $('lock-password-form').addEventListener('submit', async (event) => {
        event.preventDefault();
        try {
            showKey(await send('/api/lock/setup', 'POST', { current_password: password.value }));
            password.value = '';
            status('');
        } catch (err) {
            status(err.message);
        }
    });
    $('lock-confirm-form').addEventListener('submit', async (event) => {
        event.preventDefault();
        try {
            update(await send('/api/lock/confirm', 'POST', { code: $('lock-confirm-code').value }));
            hideKey();
            status('');
            toast('Phone code on', { tone: 'ok' });
        } catch (err) {
            status(err.message);
        }
    });
    $('lock-off').addEventListener('click', async () => {
        if (!password.value) return status('Enter your current password, then turn it off.');
        if (!window.confirm('Turn the phone code off? Anyone at a signed-in browser could then delete files.')) return;
        try {
            update(await send('/api/lock', 'DELETE', { current_password: password.value }));
            password.value = '';
            hideKey();
            status('');
            toast('Phone code off', { tone: 'ok' });
        } catch (err) {
            status(err.message);
        }
    });
    $('lock-times-form').addEventListener('submit', async (event) => {
        event.preventDefault();
        try {
            update(await send('/api/settings/lock', 'PUT', {
                idle_minutes: Number($('lock-idle').value),
                signin_days: Number($('lock-days').value),
            }));
            status('');
            toast('Saved', { tone: 'ok' });
        } catch (err) {
            status(err.message);
        }
    });

    window.addEventListener(LOCK_CHANGED, () => {
        if (!lockState().unlocked) hideKey();
    });
    getJson('/api/lock').then(show).catch((err) => console.error('Lock settings failed:', err));
}
