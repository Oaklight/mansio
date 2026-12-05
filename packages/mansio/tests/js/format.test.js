import test from 'node:test';
import assert from 'node:assert/strict';

import { senderTone, senderTones, SENDER_TONE_COUNT } from '../../src/mansio/admin/assets/format.js';

test('senderTone is deterministic for the same sender', () => {
    for (const sender of ['admin-panel', 'coordinator', '', null, undefined]) {
        assert.equal(senderTone(sender), senderTone(sender));
    }
});

test('senderTone stays inside the palette and separates known senders', () => {
    const senders = ['admin-panel', 'coordinator', 'alice', 'bob', 'system', 'pding'];
    const tones = senders.map(senderTone);
    for (const tone of tones) {
        assert.ok(Number.isInteger(tone));
        assert.ok(tone >= 1 && tone <= SENDER_TONE_COUNT);
    }
    assert.ok(new Set(tones).size > 1);
});

test('senderTones gives every visible sender a distinct slot', () => {
    const names = ['claude', 'cleanup-mansio', 'admin-panel', 'coordinator', 'alice', 'bob'];
    const tones = senderTones(names);
    assert.notEqual(tones.claude, tones['cleanup-mansio']);
    assert.equal(new Set(Object.values(tones)).size, names.length);
    for (const tone of Object.values(tones)) {
        assert.ok(tone >= 1 && tone <= SENDER_TONE_COUNT);
    }
});

test('senderTones does not depend on the order senders were seen', () => {
    const names = ['claude', 'cleanup-mansio', 'alice', 'bob'];
    const forward = senderTones(names);
    const reverse = senderTones([...names].reverse());
    assert.deepEqual(forward, reverse);
});

test('senderTone does not depend on which senders were seen first', () => {
    const initial = ['alice', 'bob', 'carol'].map(senderTone);
    senderTone('dave');
    assert.deepEqual(['alice', 'bob', 'carol'].map(senderTone), initial);
});
