import assert from 'node:assert/strict';
import test from 'node:test';

globalThis.window = { location: { origin: 'http://localhost:8741' } };
const { AdminAPI } = await import('../../src/mansio/admin/assets/api.js');

test('getChannels requests system channels only when included', async () => {
    const originalFetch = globalThis.fetch;
    const requested = [];
    globalThis.fetch = async (url) => {
        requested.push(url);
        return { status: 200, ok: true, json: async () => ({ channels: [] }) };
    };
    try {
        const api = new AdminAPI();
        assert.deepEqual(await api.getChannels(), []);
        assert.deepEqual(await api.getChannels({ includeSystem: true }), []);
        assert.deepEqual(await api.getChannels({ includeSystem: false }), []);
        assert.deepEqual(requested, [
            'http://localhost:8741/api/channels',
            'http://localhost:8741/api/channels?include_system=true',
            'http://localhost:8741/api/channels',
        ]);
    } finally {
        globalThis.fetch = originalFetch;
    }
});
