import assert from 'node:assert/strict';
import test, { after } from 'node:test';

import { buttonByText, installDom, textOf } from './dom_stub.js';

const dom = installDom();
const { ContractMismatch } = await import('../../src/mansio/admin/assets/contracts.js');
const { toAccount, toAccountKey, toGroup } = await import(
    '../../src/mansio/admin/assets/models.js'
);
const { AdminAPI } = await import('../../src/mansio/admin/assets/api.js');
const {
    accountMatches,
    changeAccountQuota,
    changeAccountState,
    parseQuotaInput,
    quotaSummary,
    render,
    validateNewAccount,
} = await import('../../src/mansio/admin/assets/views/accounts.js');

function rawAccount(overrides = {}) {
    return {
        account_id: 'acme',
        display_name: 'Acme',
        state: 'active',
        state_reason: '',
        state_changed_at: null,
        state_changed_by: null,
        max_tokens: 5,
        max_owned_channels: null,
        max_publish_per_minute: 20,
        username: 'alice',
        role: 'admin',
        agent_id: null,
        last_login_at: null,
        created_at: '2026-01-01T00:00:00Z',
        updated_at: '2026-01-02T00:00:00Z',
        updated_by: 'admin',
        user_count: 2,
        token_count: 3,
        ...overrides,
    };
}

function rawGroup(overrides = {}) {
    return {
        group_id: 'team-a',
        account_id: 'acme',
        name: 'Team A',
        created_at: '2026-01-01T00:00:00Z',
        created_by: null,
        member_count: 1,
        members: ['alice'],
        ...overrides,
    };
}

function stateResult(overrides = {}) {
    return {
        ok: true,
        account_id: 'acme',
        state: 'disabled',
        previous_state: 'active',
        changed: true,
        dry_run: false,
        tokens_affected: 3,
        account: rawAccount({ state: 'disabled' }),
        audit_event_id: 'evt-1',
        ...overrides,
    };
}

function quotaResult(overrides = {}) {
    return {
        ok: true,
        account_id: 'acme',
        account: rawAccount({ max_tokens: 8 }),
        before: { max_tokens: 5, max_owned_channels: null, max_publish_per_minute: 20 },
        changed: true,
        audit_event_id: 'evt-2',
        ...overrides,
    };
}

function rawKey(overrides = {}) {
    return {
        id: 'k1',
        account_id: 'gamma',
        key_prefix: 'act-1a2b',
        label: 'first',
        scopes: 'token_manage',
        created_at: '2026-01-01T00:00:00Z',
        created_by: 'root-id',
        last_used_at: null,
        revoked_at: null,
        key: 'act-' + '1'.repeat(48),
        ...overrides,
    };
}

function createdResult(overrides = {}) {
    return {
        ok: true,
        account: rawAccount({ account_id: 'gamma', display_name: 'Gamma' }),
        key: rawKey(),
        audit_event_id: 'evt-7',
        ...overrides,
    };
}

test('toAccount and toGroup field-check, null quotas, and deep-freeze rows', () => {
    const account = toAccount(rawAccount());
    assert.equal(Object.isFrozen(account), true);
    assert.equal(account.max_owned_channels, null);
    assert.equal(account.token_count, 3);
    assert.throws(() => toAccount(rawAccount({ max_tokens: '5' })), ContractMismatch);
    assert.throws(() => toAccount(rawAccount({ state: null })), ContractMismatch);

    const group = toGroup(rawGroup());
    assert.equal(Object.isFrozen(group), true);
    assert.equal(Object.isFrozen(group.members), true);
    assert.deepEqual(group.members, ['alice']);
    assert.equal(toGroup(rawGroup({ members: undefined })).members, null);
    assert.throws(() => toGroup(rawGroup({ members: [1] })), ContractMismatch);
});

test('account filters, quota summary, and quota input validation', () => {
    const account = toAccount(rawAccount());
    assert.equal(accountMatches(account, { search: 'acm', state: 'all' }), true);
    assert.equal(accountMatches(account, { search: 'Acme', state: 'disabled' }), false);
    assert.equal(quotaSummary(account), 'tokens 5 · publish/min 20');
    assert.equal(parseQuotaInput('12', 'max_tokens'), 12);
    assert.equal(parseQuotaInput('', 'max_tokens'), null);
    assert.throws(() => parseQuotaInput('-1', 'max_tokens'), /non-negative/);
    assert.throws(() => parseQuotaInput('1.5', 'max_tokens'), /non-negative/);
});

test('admin account and group API methods use exact paths, bodies, same-origin', async () => {
    const originalFetch = globalThis.fetch;
    const calls = [];
    globalThis.fetch = async (url, options = {}) => {
        const method = options.method || 'GET';
        calls.push({ url, method, options });
        const path = new URL(url).pathname;
        let body;
        if (path === '/api/accounts' && method === 'GET') body = { accounts: [rawAccount()] };
        else if (path === '/api/accounts' && method === 'POST') body = createdResult();
        else if (path === '/api/accounts/gamma/keys/k1/rotate' && method === 'POST') {
            body = {
                ok: true,
                key: rawKey({ key: 'act-' + '2'.repeat(48) }),
                audit_event_id: 'evt-8',
            };
        } else if (path === '/api/accounts/gamma' && method === 'DELETE') {
            body = {
                ok: true,
                account_id: 'gamma',
                deleted: true,
                disabled: false,
                tokens_affected: 0,
                keys_deleted: 1,
                audit_event_id: 'evt-9',
            };
        } else if (path === '/api/accounts/acme' && method === 'GET') {
            body = { account: rawAccount() };
        } else if (path === '/api/accounts/acme/disable') body = stateResult();
        else if (path === '/api/accounts/acme/quota') body = quotaResult();
        else if (path === '/api/groups' && method === 'GET') {
            body = { groups: [rawGroup({ members: null })] };
        } else if (path === '/api/groups' && method === 'POST') {
            body = { ok: true, group: rawGroup(), audit_event_id: 'evt-6' };
        } else if (path === '/api/groups/team-a' && method === 'GET') {
            body = { group: rawGroup() };
        } else if (path === '/api/groups/team-a' && method === 'DELETE') {
            body = {
                ok: true,
                group_id: 'team-a',
                members_removed: 1,
                acl_entries_removed: 2,
                audit_event_id: 'evt-5',
            };
        } else if (path === '/api/groups/team-a/members') {
            body = {
                ok: true,
                group_id: 'team-a',
                user_id: 'alice',
                changed: true,
                audit_event_id: 'evt-3',
            };
        } else if (path === '/api/groups/team-a/members/alice') {
            body = {
                ok: true,
                group_id: 'team-a',
                user_id: 'alice',
                changed: true,
                audit_event_id: 'evt-4',
            };
        } else {
            throw new Error(`unexpected request ${method} ${url}`);
        }
        return { status: body === undefined ? 204 : 200, ok: true, json: async () => body };
    };
    try {
        const api = new AdminAPI();
        assert.equal((await api.listAccounts()).accounts[0].account_id, 'acme');
        assert.equal((await api.getAccount('acme')).account.state, 'active');
        const state = await api.setAccountState('acme', 'disable', {
            reason: 'policy',
            dryRun: true,
        });
        assert.equal(state.changed, true);
        assert.equal(state.audit_event_id, 'evt-1');
        assert.equal((await api.setAccountQuota('acme', { max_tokens: 8 })).account.max_tokens, 8);
        const made = await api.createAccount({
            accountId: 'gamma',
            displayName: 'Gamma',
            label: 'first',
        });
        assert.equal(made.account.account_id, 'gamma');
        assert.equal(made.secret, 'act-' + '1'.repeat(48));
        assert.equal('key' in made.key, false);
        const rotated = await api.rotateAccountKey('gamma', 'k1');
        assert.equal(rotated.secret, 'act-' + '2'.repeat(48));
        assert.equal(rotated.key.id, 'k1');
        assert.equal((await api.deleteAccount('gamma')).deleted, true);
        assert.equal((await api.listGroups({ accountId: 'acme' })).groups[0].group_id, 'team-a');
        assert.equal((await api.getGroup('team-a')).group.members[0], 'alice');
        assert.equal(
            (await api.createGroup({ groupId: 'team-a', accountId: 'acme', name: 'Team A' }))
                .group.name,
            'Team A',
        );
        assert.equal((await api.deleteGroup('team-a')).acl_entries_removed, 2);
        assert.equal((await api.addGroupMember('team-a', 'alice')).changed, true);
        assert.equal((await api.removeGroupMember('team-a', 'alice')).changed, true);

        const mutation = calls.find((call) => call.url.endsWith('/accounts/acme/disable'));
        assert.equal(mutation.method, 'POST');
        assert.equal(mutation.options.credentials, 'same-origin');
        assert.equal(mutation.options.body, JSON.stringify({ reason: 'policy', dry_run: true }));
        const groupCreate = calls.find(
            (call) => call.url.endsWith('/api/groups') && call.method === 'POST',
        );
        assert.equal(
            groupCreate.options.body,
            JSON.stringify({ group_id: 'team-a', account_id: 'acme', name: 'Team A' }),
        );
        assert.ok(
            calls.some((call) => call.url.endsWith('/api/groups?account_id=acme')),
        );
        const accountCreate = calls.find(
            (call) => call.url.endsWith('/api/accounts') && call.method === 'POST',
        );
        assert.equal(
            accountCreate.options.body,
            JSON.stringify({ account_id: 'gamma', display_name: 'Gamma', label: 'first' }),
        );
        assert.ok(
            calls.some(
                (call) =>
                    call.url.endsWith('/api/accounts/gamma/keys/k1/rotate') &&
                    call.method === 'POST',
            ),
        );
        assert.ok(
            calls.some(
                (call) => call.url.endsWith('/api/accounts/gamma') && call.method === 'DELETE',
            ),
        );
    } finally {
        globalThis.fetch = originalFetch;
    }
});

test('account renderer shows list quotas and detail actions', async () => {
    const { api } = await import('../../src/mansio/admin/assets/api.js');
    const original = {
        me: api.me,
        listAccounts: api.listAccounts,
        getAccount: api.getAccount,
        getMyAgent: api.getMyAgent,
    };
    api.me = async () => ({ account_id: 'root', username: 'root', role: 'root', legacy: false });
    api.getMyAgent = async () => ({ agent: null });
    api.listAccounts = async () => ({ accounts: [toAccount(rawAccount())] });
    api.getAccount = async () => ({ account: toAccount(rawAccount()) });
    try {
        const result = await render(
            { id: 'acme' },
            { refresh: () => {}, navigate: () => {} },
        );
        const mainText = textOf(result.main);
        assert.match(mainText, /Accounts/);
        assert.match(mainText, /acme/);
        assert.match(mainText, /tokens 5/);
        const detailText = textOf(result.detail);
        assert.match(detailText, /Quotas/);
        assert.match(detailText, /Max tokens/);
        assert.match(detailText, /Disable/);
    } finally {
        Object.assign(api, original);
    }
});

test('root sees create-account and delete-account controls; account admins do not', async () => {
    const { api } = await import('../../src/mansio/admin/assets/api.js');
    const original = {
        me: api.me,
        listAccounts: api.listAccounts,
        getAccount: api.getAccount,
        listAccountKeys: api.listAccountKeys,
    };
    const ctx = { refresh: () => {}, navigate: () => {} };
    api.listAccounts = async () => ({ accounts: [toAccount(rawAccount())] });
    api.getAccount = async () => ({ account: toAccount(rawAccount()) });
    api.listAccountKeys = async () => ({ keys: [toAccountKey(rawKey({ account_id: 'acme' }))] });
    try {
        api.me = async () => ({
            id: 'r',
            username: 'root',
            role: 'root',
            account_id: null,
            legacy: false,
        });
        const root = await render({ id: 'acme' }, ctx);
        assert.ok(buttonByText(root.main, 'Create account'));
        assert.match(textOf(root.detail), /Delete account/);
        buttonByText(root.main, 'Create account').listeners.click[0]();
        assert.equal(dom.document.body.querySelectorAll('input').length, 3);
        buttonByText(dom.document.body, 'Cancel').listeners.click[0]();

        api.me = async () => ({
            id: 'a',
            username: 'alice',
            role: 'admin',
            account_id: 'acme',
            legacy: false,
        });
        const limited = await render({ id: 'acme' }, ctx);
        assert.equal(buttonByText(limited.main, 'Create account'), null);
        assert.doesNotMatch(textOf(limited.detail), /Delete account/);
    } finally {
        Object.assign(api, original);
    }
});

test('account renderer returns the error state when the API fails', async () => {
    const { api } = await import('../../src/mansio/admin/assets/api.js');
    const original = { me: api.me, listAccounts: api.listAccounts };
    api.me = async () => ({ account_id: 'root', username: 'root', role: 'root', legacy: false });
    api.listAccounts = async () => {
        throw new Error('accounts unavailable');
    };
    try {
        const result = await render({ id: null }, { refresh: () => {}, navigate: () => {} });
        assert.match(textOf(result.main), /Something went wrong/);
        assert.match(textOf(result.main), /accounts unavailable/);
    } finally {
        Object.assign(api, original);
    }
});

test('account mutation handlers pass reason, dry-run, and parsed quota limits', async () => {
    const calls = [];
    const client = {
        async setAccountState(...args) {
            calls.push(['state', ...args]);
            return stateResult({ dry_run: args[2].dryRun });
        },
        async setAccountQuota(...args) {
            calls.push(['quota', ...args]);
            return quotaResult();
        },
    };
    const state = await changeAccountState(
        'acme',
        'disable',
        { reason: 'policy', dryRun: true },
        client,
    );
    assert.equal(state.dry_run, true);
    assert.deepEqual(calls[0], [
        'state',
        'acme',
        'disable',
        { reason: 'policy', dryRun: true },
    ]);
    await changeAccountQuota(
        'acme',
        {
            max_tokens: parseQuotaInput('8', 'max_tokens'),
            max_owned_channels: parseQuotaInput('', 'max_owned_channels'),
        },
        client,
    );
    assert.deepEqual(calls[1], [
        'quota',
        'acme',
        { max_tokens: 8, max_owned_channels: null },
    ]);
});

after(() => dom.cleanup());
