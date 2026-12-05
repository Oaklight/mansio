import assert from 'node:assert/strict';
import test, { after } from 'node:test';

import { installDom, textOf } from './dom_stub.js';

const dom = installDom();
const { toAccount, toGroup } = await import('../../src/mansio/admin/assets/models.js');
const {
    addMemberRecord,
    createGroupRecord,
    deleteGroupRecord,
    filterGroups,
    groupMembers,
    removeMemberRecord,
    render,
} = await import('../../src/mansio/admin/assets/views/groups.js');

function rawAccount(overrides = {}) {
    return {
        account_id: 'acme',
        display_name: 'Acme',
        state: 'active',
        state_reason: '',
        state_changed_at: null,
        state_changed_by: null,
        max_tokens: null,
        max_owned_channels: null,
        max_publish_per_minute: null,
        created_at: '2026-01-01T00:00:00Z',
        updated_at: '2026-01-01T00:00:00Z',
        updated_by: null,
        user_count: 1,
        token_count: 1,
        ...overrides,
    };
}

function rawGroup(overrides = {}) {
    return {
        group_id: 'team-a',
        account_id: 'acme',
        name: 'Team A',
        created_at: '2026-01-01T00:00:00Z',
        created_by: 'admin',
        member_count: 1,
        members: ['alice'],
        ...overrides,
    };
}

test('group filters and member extraction handle list and detail rows', () => {
    const accounts = [toAccount(rawAccount()), toAccount(rawAccount({ account_id: 'beta' }))];
    const groups = [
        toGroup(rawGroup({ members: null })),
        toGroup(rawGroup({ group_id: 'team-b', account_id: 'beta', name: 'B' })),
    ];
    assert.deepEqual(
        filterGroups(groups, { accountId: 'acme', search: '' }).map((group) => group.group_id),
        ['team-a'],
    );
    assert.deepEqual(
        filterGroups(groups, { accountId: '', search: 'team-b' }).map((group) => group.group_id),
        ['team-b'],
    );
    assert.deepEqual(groupMembers(groups[0]), []);
    assert.deepEqual(groupMembers(groups[1]), ['alice']);
    assert.equal(accounts.length, 2);
});

test('group renderer shows account-filtered list and member detail', async () => {
    const { api } = await import('../../src/mansio/admin/assets/api.js');
    const original = {
        listAccounts: api.listAccounts,
        listGroups: api.listGroups,
        getGroup: api.getGroup,
    };
    api.listAccounts = async () => ({ accounts: [toAccount(rawAccount())] });
    api.listGroups = async () => ({ groups: [toGroup(rawGroup({ members: null }))] });
    api.getGroup = async () => ({ group: toGroup(rawGroup()) });
    try {
        const result = await render(
            { id: 'team-a' },
            { refresh: () => {}, navigate: () => {} },
        );
        const mainText = textOf(result.main);
        assert.match(mainText, /Groups/);
        assert.match(mainText, /team-a/);
        assert.match(mainText, /Acme/);
        const detailText = textOf(result.detail);
        assert.match(detailText, /Members \(1\)/);
        assert.match(detailText, /alice/);
        assert.match(detailText, /Add member/);
        assert.match(detailText, /Delete group/);
    } finally {
        api.listAccounts = original.listAccounts;
        api.listGroups = original.listGroups;
        api.getGroup = original.getGroup;
    }
});

test('group renderer returns the error state when loading fails', async () => {
    const { api } = await import('../../src/mansio/admin/assets/api.js');
    const original = {
        listAccounts: api.listAccounts,
        listGroups: api.listGroups,
    };
    api.listAccounts = async () => {
        throw new Error('groups unavailable');
    };
    api.listGroups = async () => ({ groups: [] });
    try {
        const result = await render({ id: null }, { refresh: () => {}, navigate: () => {} });
        assert.match(textOf(result.main), /Something went wrong/);
        assert.match(textOf(result.main), /groups unavailable/);
    } finally {
        api.listAccounts = original.listAccounts;
        api.listGroups = original.listGroups;
    }
});

test('group mutation handlers pass exact create, member, and delete inputs', async () => {
    const calls = [];
    const client = {
        async createGroup(payload) {
            calls.push(['create', payload]);
            return { group: toGroup(rawGroup()), audit_error: null };
        },
        async addGroupMember(...args) {
            calls.push(['add', ...args]);
            return { changed: true };
        },
        async removeGroupMember(...args) {
            calls.push(['remove', ...args]);
            return { changed: true };
        },
        async deleteGroup(...args) {
            calls.push(['delete', ...args]);
            return { members_removed: 1, acl_entries_removed: 2 };
        },
    };
    await createGroupRecord(
        { groupId: 'team-a', accountId: 'acme', name: 'Team A' },
        client,
    );
    await addMemberRecord('team-a', 'alice', client);
    await removeMemberRecord('team-a', 'alice', client);
    await deleteGroupRecord('team-a', client);
    assert.deepEqual(calls, [
        ['create', { groupId: 'team-a', accountId: 'acme', name: 'Team A' }],
        ['add', 'team-a', 'alice'],
        ['remove', 'team-a', 'alice'],
        ['delete', 'team-a'],
    ]);
});

test('group renderer explains the empty-account precondition', async () => {
    const { api } = await import('../../src/mansio/admin/assets/api.js');
    const original = {
        listAccounts: api.listAccounts,
        listGroups: api.listGroups,
    };
    api.listAccounts = async () => ({ accounts: [] });
    api.listGroups = async () => ({ groups: [] });
    try {
        const result = await render({ id: null }, { refresh: () => {}, navigate: () => {} });
        assert.match(textOf(result.main), /No accounts yet/);
        assert.match(textOf(result.main), /agent token/);
    } finally {
        api.listAccounts = original.listAccounts;
        api.listGroups = original.listGroups;
    }
});

after(() => dom.cleanup());
