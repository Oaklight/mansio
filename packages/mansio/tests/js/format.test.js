import test from 'node:test';
import assert from 'node:assert/strict';

import { senderTone } from '../../src/mansio/admin/assets/format.js';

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
        assert.ok(tone >= 1 && tone <= 8);
    }
    assert.ok(new Set(tones).size > 1);
});

test('senderTone does not depend on which senders were seen first', () => {
    const initial = ['alice', 'bob', 'carol'].map(senderTone);
    senderTone('dave');
    assert.deepEqual(['alice', 'bob', 'carol'].map(senderTone), initial);
});
