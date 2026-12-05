import assert from 'node:assert/strict';
import test from 'node:test';

import { ContractMismatch } from '../../src/mansio/admin/assets/contracts.js';
import { toConfig } from '../../src/mansio/admin/assets/models.js';

globalThis.window = { location: { origin: 'http://localhost:8741' } };
const { AdminAPI, api } = await import('../../src/mansio/admin/assets/api.js');
const { configGroups, render, validateConfigValue } = await import(
    '../../src/mansio/admin/assets/views/system.js'
);

function field(key, overrides = {}) {
    return {
        key,
        label: key,
        value: 'INFO',
        source: 'default',
        secret: false,
        restart_required: false,
        editable: true,
        group: 'Logging',
        value_type: 'string',
        cli_hint: `mansio serve --${key.replaceAll('_', '-')} INFO`,
        note: '',
        ...overrides,
    };
}

function document() {
    return {
        fields: [
            field('admin.listen', { group: 'Network', editable: false, restart_required: true, value: '127.0.0.1:8741' }),
            field('log_level'),
            field('auth.admin_password', { group: 'Auth', editable: false, secret: true, value: '<redacted>' }),
            field('presence_timeout_seconds', { group: 'Backend', value: '120', value_type: 'number' }),
        ],
        audit: [{ key: 'log_level', user: 'admin-session', timestamp: '2026-01-01T00:00:00Z', old: 'INFO', new: 'DEBUG' }],
        settings_file: '/tmp/mansio-settings.json',
    };
}

test('toConfig deep-freezes fields and audit rows', () => {
    const config = toConfig(document());
    assert.equal(Object.isFrozen(config), true);
    assert.equal(Object.isFrozen(config.fields), true);
    assert.equal(Object.isFrozen(config.fields[0]), true);
    assert.equal(Object.isFrozen(config.audit[0]), true);
    assert.equal(config.fields[2].value, '<redacted>');
    assert.throws(() => toConfig({ ...document(), audit: {} }), ContractMismatch);
});

test('configGroups uses the documented order and keeps unknown groups last', () => {
    const config = toConfig(document());
    assert.deepEqual(
        configGroups(config.fields).map(([name, fields]) => [name, fields.map((item) => item.key)]),
        [
            ['Network', ['admin.listen']],
            ['Backend', ['presence_timeout_seconds']],
            ['Auth', ['auth.admin_password']],
            ['Logging', ['log_level']],
        ],
    );
});

test('validateConfigValue checks the two live fields', () => {
    const timeout = field('presence_timeout_seconds', { value: '120', value_type: 'number' });
    const level = field('log_level');
    assert.equal(validateConfigValue(timeout, '30'), null);
    assert.equal(validateConfigValue(timeout, '3600'), null);
    assert.match(validateConfigValue(timeout, '29'), /30 and 3600/);
    assert.match(validateConfigValue(timeout, 'abc'), /whole number/);
    assert.equal(validateConfigValue(level, 'debug'), null);
    assert.match(validateConfigValue(level, 'TRACE'), /DEBUG, INFO/);
});

test('getConfig and updateConfig use the generated parser and PATCH guard', async () => {
    const originalFetch = globalThis.fetch;
    const calls = [];
    globalThis.fetch = async (url, options = {}) => {
        calls.push({ url, options });
        return { status: 200, ok: true, json: async () => document() };
    };
    try {
        const api = new AdminAPI();
        const config = await api.getConfig();
        assert.equal(config.fields.length, 4);
        assert.equal(calls[0].url, 'http://localhost:8741/api/config');
        assert.equal(calls[0].options.method, undefined);

        await api.updateConfig({ log_level: 'DEBUG' });
        assert.equal(calls[1].url, 'http://localhost:8741/api/config');
        assert.equal(calls[1].options.method, 'PATCH');
        assert.equal(calls[1].options.headers['X-Mansio-Admin-Action'], 'config');
        assert.equal(calls[1].options.body, JSON.stringify({ values: { log_level: 'DEBUG' } }));

        await api.updateConfig({ legacy_cursor_mirror: true });
        assert.equal(
            calls[2].options.body,
            JSON.stringify({ values: { legacy_cursor_mirror: true } }),
        );
    } finally {
        globalThis.fetch = originalFetch;
    }
});

class FakeNode {
    constructor(tagName) {
        this.tagName = tagName;
        this.children = [];
        this.attributes = {};
        this.dataset = {};
        this.listeners = {};
        this.className = '';
        this.textContent = '';
        this.value = '';
        this.checked = false;
        this.disabled = false;
        this.selected = false;
        this.classList = {
            add() {},
            remove() {},
            toggle() {},
            contains() {
                return false;
            },
        };
    }

    appendChild(child) {
        this.children.push(child);
        return child;
    }

    setAttribute(name, value) {
        this.attributes[name] = String(value);
    }

    addEventListener(event, handler) {
        (this.listeners[event] ||= []).push(handler);
    }
}

function booleanDocument() {
    const value = document();
    value.fields.push(
        field('legacy_cursor_mirror', {
            group: 'Backend',
            value: 'false',
            value_type: 'boolean',
        }),
    );
    return value;
}

function nodeByConfigKey(node, key) {
    if (node.dataset?.configKey === key) return node;
    for (const child of node.children || []) {
        const found = nodeByConfigKey(child, key);
        if (found) return found;
    }
    return null;
}

test('boolean config field renders a checkbox and PATCHes a JSON boolean', async () => {
    const originalDocument = globalThis.document;
    const originalNode = globalThis.Node;
    const originalGetSystem = api.getSystem;
    const originalGetConfig = api.getConfig;
    const originalUpdateConfig = api.updateConfig;
    const patches = [];
    let refreshes = 0;
    globalThis.Node = FakeNode;
    globalThis.document = {
        createElement: (tag) => new FakeNode(tag),
        createElementNS: (_namespace, tag) => new FakeNode(tag),
        createTextNode: (text) => {
            const node = new FakeNode('#text');
            node.textContent = text;
            return node;
        },
    };
    api.getSystem = async () => ({
        version: '1.0',
        backend: { type: 'memory' },
        tokens: { configured: 0 },
    });
    api.getConfig = async () => toConfig(booleanDocument());
    api.updateConfig = async (values) => {
        patches.push(values);
        return toConfig(booleanDocument());
    };
    try {
        const { main } = await render({}, { refresh: () => (refreshes += 1) });
        const checkbox = nodeByConfigKey(main, 'legacy_cursor_mirror');
        assert.ok(checkbox);
        assert.equal(checkbox.attributes.type, 'checkbox');
        assert.equal(checkbox.checked, false);
        assert.equal(
            nodeByConfigKey(main, 'presence_timeout_seconds').attributes.type,
            'number',
        );
        assert.equal(nodeByConfigKey(main, 'log_level').tagName, 'select');

        checkbox.checked = true;
        await checkbox.listeners.change[0]({ target: checkbox });

        assert.deepEqual(patches, [{ legacy_cursor_mirror: true }]);
        assert.equal(refreshes, 1);
    } finally {
        api.getSystem = originalGetSystem;
        api.getConfig = originalGetConfig;
        api.updateConfig = originalUpdateConfig;
        globalThis.document = originalDocument;
        globalThis.Node = originalNode;
    }
});
