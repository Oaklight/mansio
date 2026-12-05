import assert from 'node:assert/strict';
import test from 'node:test';

import { ContractMismatch } from '../../src/mansio/admin/assets/contracts.js';
import { toConfig } from '../../src/mansio/admin/assets/models.js';

globalThis.window = { location: { origin: 'http://localhost:8741' } };
const { AdminAPI } = await import('../../src/mansio/admin/assets/api.js');
const { configGroups, validateConfigValue } = await import('../../src/mansio/admin/assets/views/system.js');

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
    } finally {
        globalThis.fetch = originalFetch;
    }
});
