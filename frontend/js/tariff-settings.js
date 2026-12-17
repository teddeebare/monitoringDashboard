/* Settings, Power cost: the electricity price behind the running cost
   (backend/tariff.py). With no peak months ticked there is one flat price. */

import { getJson } from './api.js';
import { send, statusLine } from './settings-form.js';

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const $ = (id) => document.getElementById(id);

const number = (id) => ($(id).value === '' ? null : Number($(id).value));

function show(tariff) {
    $('tariff-price').value = tariff.off_peak;
    $('tariff-peak').value = tariff.peak;
    $('tariff-from').value = tariff.peak_hours[0];
    $('tariff-to').value = tariff.peak_hours[1];
    $('tariff-tax').value = Math.round(tariff.gst * 1000) / 10;
    for (const box of $('tariff-months').querySelectorAll('input')) {
        box.checked = tariff.peak_months.includes(Number(box.value));
    }
}

async function save(event) {
    event.preventDefault();
    const tax = number('tariff-tax');
    const months = [...$('tariff-months').querySelectorAll('input:checked')].map((box) => Number(box.value));
    try {
        show(await send('/api/settings/tariff', 'PUT', {
            off_peak: number('tariff-price'),
            peak: number('tariff-peak'),
            peak_hours: [number('tariff-from'), number('tariff-to')],
            peak_months: months,
            gst: tax === null ? null : tax / 100,
        }));
        statusLine($('tariff-status'), 'Saved. Reload the Devices page to see the new cost.', true);
    } catch (err) {
        statusLine($('tariff-status'), err.message);
    }
}

export async function startTariffSettings() {
    $('tariff-months').innerHTML = MONTHS.map((name, i) =>
        `<label class="check"><input type="checkbox" value="${i + 1}"><span>${name}</span></label>`).join('');
    $('tariff-form').addEventListener('submit', save);
    try {
        show(await getJson('/api/settings/tariff'));
    } catch (err) {
        statusLine($('tariff-status'), err.message);
    }
}
