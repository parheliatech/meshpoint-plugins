const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const tick = () => new Promise(resolve => setImmediate(resolve));
const IDLE = { running: false, bind: 'localhost', keep_running: false, port: 1234, clients: [], dongle: {} };

/* The panel on a stand-in DOM. Requests wait in `calls` until the test answers them. */
async function lab(status = IDLE) {
    const calls = [], elements = {};
    const element = () => ({
        style: {}, value: '', checked: false, disabled: false, textContent: '', innerHTML: '', listeners: {},
        classList: { toggle() {} },
        addEventListener(name, fn) { this.listeners[name] = fn; },
        querySelector: () => element(),
    });
    const root = { innerHTML: '', querySelector: s => (elements[s] = elements[s] || element()) };
    const document = { activeElement: null, createElement: element };
    let hook;
    const window = {
        location: { hostname: 'meshpoint.local' }, confirm: () => true, registerPageHook: h => { hook = h; },
    };
    const fetch = (url, options = {}) => new Promise((resolve, reject) => calls.push({
        url, method: options.method || 'GET', fail: reject,
        answer: (code, body) => resolve({ ok: code < 400, status: code, json: async () => body }),
    }));
    vm.runInContext(fs.readFileSync(path.join(__dirname, '../apps/rtltcp/frontend/rtltcp_panel.js'), 'utf8'),
        vm.createContext({ window, document, fetch, console }));
    const panel = hook.make();
    panel.mount(root);
    const el = name => root.querySelector(`[data-rt-${name}]`);
    const poll = async (body) => {
        panel._refresh();
        calls.at(-1).answer(200, body);
        await tick();
    };
    /* What a user does: change a control, which keeps the focus or loses it to Start. */
    const change = (name, value, focusOn = name) => {
        const control = el(name);
        control[typeof value === 'boolean' ? 'checked' : 'value'] = value;
        document.activeElement = el(focusOn);
        control.listeners.change();
        return calls.at(-1);
    };
    await poll(status);
    return { calls, window, el, poll, change, panel };
}

const failures = {
    'the server refuses': call => call.answer(403, { detail: 'read-only' }),
    'the reply is not JSON': call => call.answer(500, undefined),
    'the connection drops': call => call.fail(new Error('offline')),
};

for (const [name, fail] of Object.entries(failures)) {
    test(`a failed save restores who can connect and Keep running: ${name}`, async () => {
        for (const [control, value, saved] of [['bind', 'all', 'localhost'], ['keep', true, false]]) {
            for (const focusOn of [control, 'start']) {
                const { el, poll, change } = await lab();
                const prop = control === 'bind' ? 'value' : 'checked';
                assert.equal(el('start').disabled, false);
                const call = change(control, value, focusOn);
                assert.equal(call.method, 'PUT');
                assert.equal(el('start').disabled, true, 'Start must wait for the save');
                assert.equal(el(control)[prop], value);
                fail(call);
                await tick();
                assert.equal(el(control)[prop], saved);
                assert.equal(el('start').disabled, false);
                assert.match(el('warning').textContent, /not saved/);
                await poll(IDLE);
                assert.match(el('warning').textContent, /not saved/, 'the next status poll must not hide it');
            }
        }
    });
}

test('a successful save shows the confirmed value and clears an earlier failure', async () => {
    const { el, change } = await lab();
    change('bind', 'tailscale').answer(403, { detail: 'read-only' });
    await tick();
    change('bind', 'tailscale').answer(200, { ...IDLE, bind: 'tailscale' });
    await tick();
    assert.equal(el('bind').value, 'tailscale');
    assert.equal(el('start').disabled, false);
    assert.equal(el('warning').style.display, 'none');
});

test('Start does nothing while a setting is being saved', async () => {
    const { calls, el, change } = await lab();
    change('bind', 'all');
    const before = calls.length;
    el('start').listeners.click();
    assert.equal(calls.length, before);
});

test('a status reply from before a save cannot undo it', async () => {
    const { calls, el, change, panel } = await lab();
    panel._refresh();
    const old = calls.at(-1);
    change('bind', 'all', 'start').answer(200, { ...IDLE, bind: 'all' });
    await tick();
    old.answer(200, IDLE);
    await tick();
    assert.equal(el('bind').value, 'all');
});

test('declining the local network warning restores the choice without saving', async () => {
    const { calls, window, el, change } = await lab();
    window.confirm = () => false;
    const before = calls.length;
    change('bind', 'all');
    assert.equal(calls.length, before);
    assert.equal(el('bind').value, 'localhost');
});

test('Start stays disabled once the server is running', async () => {
    const { calls, el } = await lab();
    el('start').listeners.click();
    assert.equal(el('start').disabled, true);
    calls.at(-1).answer(200, { ...IDLE, running: true });
    await tick();
    assert.equal(el('start').disabled, true);
    assert.equal(el('stop').disabled, false);
});
