import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import test, { after } from 'node:test';

import { buttonByText, installDom, textOf } from './dom_stub.js';

const dom = installDom();
const { toAccount, toAccountKey, toAdminUser, toLinkedAgent, toUser } = await import(
    '../../src/mansio/admin/assets/models.js'
);
const { api, ApiError } = await import('../../src/mansio/admin/assets/api.js');
const accountsView = await import('../../src/mansio/admin/assets/views/accounts.js');
const adminUsers = await import('../../src/mansio/admin/assets/views/admin_users.js');
const usersView = await import('../../src/mansio/admin/assets/views/users.js');

function rawKey(overrides = {}) {
    return {
        id: 'k1',
        account_id: 'acme',
        key_prefix: 'act-1a2b',
        label: 'ci',
        scopes: 'token_manage',
        created_at: '2026-01-01T00:00:00Z',
        created_by: 'root-id',
        last_used_at: null,
        revoked_at: null,
        ...overrides,
    };
}

function rawAdminUser(overrides = {}) {
    return {
        id: 'u1',
        username: 'alice',
        role: 'admin',
        account_id: 'acme',
        agent_id: null,
        state: 'active',
        created_at: '2026-01-01T00:00:00Z',
        updated_at: '2026-01-01T00:00:00Z',
        last_login_at: null,
        ...overrides,
    };
}

function rawAccount() {
    return {
        account_id: 'acme',
        display_name: '',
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
    };
}

const ctx = { refresh: () => {}, navigate: () => {} };

test('models keep the secret-free key and admin user fields', () => {
    const key = toAccountKey(rawKey());
    assert.deepEqual(Object.keys(key).sort(), [
        'account_id', 'created_at', 'created_by', 'id', 'key_prefix', 'label',
        'last_used_at', 'revoked_at', 'scopes',
    ]);
    const user = toAdminUser(rawAdminUser());
    assert.equal(user.username, 'alice');
    assert.equal('password_hash' in user, false);
    assert.throws(() => toAccountKey({ ...rawKey(), id: 5 }));
    assert.throws(() => toAdminUser({ ...rawAdminUser(), state: null }));
});

test('roster rows carry the account and the presence metadata', () => {
    const user = toUser({
        user_id: 'agent-one',
        token_count: 1,
        last_active: null,
        status: 'online',
        last_seen: null,
        account_id: 'acme',
        presence_metadata: { runtime: 'claude', cwd: '/home/p/work/mansio', host: 'box', tmux: { pane: '%3' } },
    });
    assert.equal(user.account_id, 'acme');
    assert.equal(
        usersView.presenceSummary(user.presence_metadata),
        'claude · box · …/work/mansio · tmux %3',
    );
    assert.equal(toUser({ user_id: 'x', token_count: 0, status: 'unknown' }).presence_metadata, null);
});

test('presence helpers tolerate missing and odd metadata', () => {
    assert.equal(usersView.presenceSummary(null), '');
    assert.equal(usersView.presenceSummary({}), '');
    assert.equal(usersView.presenceSummary({ runtime: 5, tmux: { pane: 3 } }), '');
    assert.equal(usersView.shortPath('/a'), '/a');
    assert.equal(usersView.shortPath('/a/b/c/d'), '…/c/d');
    assert.deepEqual(usersView.metadataRows({ pid: 7, tmux: { pane: '%1' }, cwd: '/x' }), [
        ['cwd', '/x'],
        ['pid', '7'],
        ['tmux', '{"pane":"%1"}'],
    ]);
});

test('account filter lists distinct accounts and narrows the roster', () => {
    const rows = [
        { user_id: 'a', account_id: 'acme' },
        { user_id: 'b', account_id: 'beta' },
        { user_id: 'c', account_id: 'acme' },
        { user_id: 'd', account_id: null },
    ];
    assert.deepEqual(usersView.accountChoices(rows), ['acme', 'beta']);
    assert.deepEqual(usersView.filterByAccount(rows, 'acme').map((r) => r.user_id), ['a', 'c']);
    assert.equal(usersView.filterByAccount(rows, 'all').length, 4);
});

test('key helpers count active keys and enforce the cap', () => {
    const keys = [rawKey({ id: 'a' }), rawKey({ id: 'b', revoked_at: '2026-01-02T00:00:00Z' })].map(toAccountKey);
    assert.equal(accountsView.keyState(keys[0]), 'active');
    assert.equal(accountsView.keyState(keys[1]), 'revoked');
    assert.equal(accountsView.activeKeys(keys).length, 1);
    assert.equal(accountsView.keyCreateBlockedReason(keys), null);
    const full = ['a', 'b', 'c'].map((id) => toAccountKey(rawKey({ id })));
    assert.match(accountsView.keyCreateBlockedReason(full), /at most 3 active keys/);
});

test('the keys section lists keys without a secret and offers create and revoke', async () => {
    const original = api.listAccountKeys;
    api.listAccountKeys = async () => ({
        keys: [rawKey({ id: 'a' }), rawKey({ id: 'b', label: 'old', revoked_at: '2026-01-02T00:00:00Z' })].map(toAccountKey),
    });
    try {
        const section = await accountsView.keysSection(toAccount(rawAccount()), ctx);
        const text = textOf(section);
        assert.match(text, /Account keys \(1 active\)/);
        assert.match(text, /act-1a2b/);
        assert.match(text, /revoked/);
        assert.match(text, /New key/);
        assert.match(text, /Revoke/);
        assert.doesNotMatch(text, /act-[0-9a-f]{20}/);
    } finally {
        api.listAccountKeys = original;
    }
});

test('the keys section says root manages keys when the server answers 403', async () => {
    const original = api.listAccountKeys;
    api.listAccountKeys = async () => {
        throw new ApiError(403, 'Forbidden', 'nope');
    };
    try {
        const text = textOf(await accountsView.keysSection(toAccount(rawAccount()), ctx));
        assert.match(text, /managed by the root admin/);
        assert.doesNotMatch(text, /New key/);
    } finally {
        api.listAccountKeys = original;
    }
});

test('admin user validation mirrors the server rules', () => {
    const ok = { username: 'alice', password: 'longenough', accountId: 'acme' };
    assert.equal(adminUsers.validateNewUser(ok), null);
    assert.match(adminUsers.validateNewUser({ ...ok, username: 'Bad Name' }), /Username/);
    assert.match(adminUsers.validateNewUser({ ...ok, username: 'ab' }), /Username/);
    assert.match(adminUsers.validateNewUser({ ...ok, password: 'short' }), /at least 8/);
    assert.match(adminUsers.validateNewUser({ ...ok, password: 'x'.repeat(257) }), /at most 256/);
    assert.match(adminUsers.validateNewUser({ ...ok, accountId: '' }), /account/);
});

test('password change needs the current password only for oneself and a match', () => {
    const base = { current: 'old-password', next: 'new-password', confirm: 'new-password', needsCurrent: true };
    assert.equal(adminUsers.validatePasswordChange(base), null);
    assert.match(adminUsers.validatePasswordChange({ ...base, current: '' }), /current password/);
    assert.equal(adminUsers.validatePasswordChange({ ...base, current: '', needsCurrent: false }), null);
    assert.match(adminUsers.validatePasswordChange({ ...base, confirm: 'different' }), /do not match/);
    assert.match(adminUsers.validatePasswordChange({ ...base, next: 'short', confirm: 'short' }), /at least 8/);
});

test('role labels and the state toggle rules', () => {
    const root = toAdminUser(rawAdminUser({ id: 'r', username: 'root', role: 'root', account_id: null }));
    const alice = toAdminUser(rawAdminUser());
    assert.equal(adminUsers.roleLabel(root), 'root (all accounts)');
    assert.equal(adminUsers.roleLabel(alice), 'admin of acme');
    assert.equal(adminUsers.nextState(alice), 'disabled');
    assert.equal(adminUsers.nextState({ ...alice, state: 'disabled' }), 'active');
    const me = { id: 'r', role: 'root' };
    assert.equal(adminUsers.canToggle(alice, me), true);
    assert.equal(adminUsers.canToggle(root, me), false);
    assert.equal(adminUsers.canToggle(alice, { id: 'u1', role: 'admin' }), false);
    assert.equal(adminUsers.canToggle(alice, { id: 'x', role: 'admin' }), false);
});

test('password fields are masked, autocomplete-hinted, start empty and are wiped', () => {
    const field = adminUsers.passwordField('New password', 'new-password');
    assert.equal(field.input.getAttribute('type'), 'password');
    assert.equal(field.input.getAttribute('autocomplete'), 'new-password');
    assert.equal(field.input.value, '');
    field.input.value = 'typed-secret';
    field.wipe();
    assert.equal(field.input.value, '');
});

test('the password dialog has masked empty inputs and clears them when closed', () => {
    const me = { id: 'u1', role: 'admin' };
    const user = toAdminUser(rawAdminUser());
    const ownBody = dom.document.body;
    adminUsers.passwordDialog(user, me, () => {});
    const inputs = ownBody.querySelectorAll('input');
    assert.equal(inputs.length, 3); // current, new, confirm: it is my own password
    assert.deepEqual(
        inputs.map((input) => [input.getAttribute('type'), input.getAttribute('autocomplete'), input.value]),
        [
            ['password', 'current-password', ''],
            ['password', 'new-password', ''],
            ['password', 'new-password', ''],
        ],
    );
    inputs.forEach((input, index) => (input.value = `secret-${index}`));
    buttonByText(ownBody, 'Cancel').listeners.click[0]();
    assert.deepEqual(inputs.map((input) => input.value), ['', '', '']);
    assert.equal(ownBody.querySelectorAll('input').length, 0); // the dialog is gone
});

test('root resetting another user sees no current-password field', () => {
    const body = dom.document.body;
    adminUsers.passwordDialog(toAdminUser(rawAdminUser()), { id: 'r', role: 'root' }, () => {});
    const inputs = body.querySelectorAll('input');
    assert.equal(inputs.length, 2);
    buttonByText(body, 'Cancel').listeners.click[0]();
});

test('user-facing strings render real characters, not escape sequences', async () => {
    const original = {
        me: api.me,
        listAdminUsers: api.listAdminUsers,
        listAccounts: api.listAccounts,
        getMyAgent: api.getMyAgent,
    };
    api.getMyAgent = async () => ({ agent: null });
    api.me = async () => ({ id: 'r', username: 'root', role: 'root', account_id: null, legacy: false });
    api.listAdminUsers = async () => ({ users: [toAdminUser(rawAdminUser())] });
    api.listAccounts = async () => ({ accounts: [toAccount(rawAccount())] });
    try {
        const result = await adminUsers.render({ id: null }, ctx);
        const text = textOf(result.main);
        assert.match(text, /1 admin user\(s\) \u00b7 signed in as root/);
        assert.doesNotMatch(text, /\\u[0-9a-f]{4}/i);
    } finally {
        Object.assign(api, original);
    }
});

test('no view source contains a double-escaped unicode sequence', () => {
    const dir = new URL('../../src/mansio/admin/assets/views/', import.meta.url);
    for (const name of readdirSync(dir)) {
        const source = readFileSync(new URL(name, dir), 'utf8');
        assert.doesNotMatch(source, /\\\\u[0-9a-fA-F]{4}/, `${name} has a double-escaped \\u sequence`);
    }
});

test('the roster account filter falls back to all when its account is gone', () => {
    assert.equal(usersView.resolveAccountFilter('all', ['acme']), 'all');
    assert.equal(usersView.resolveAccountFilter('acme', ['acme', 'beta']), 'acme');
    assert.equal(usersView.resolveAccountFilter('gone', ['acme']), 'all');
    assert.equal(usersView.resolveAccountFilter('gone', []), 'all');
});

test('the admin users page lists users and the detail never shows a password', async () => {
    const original = {
        me: api.me,
        listAdminUsers: api.listAdminUsers,
        listAccounts: api.listAccounts,
        getMyAgent: api.getMyAgent,
    };
    api.getMyAgent = async () => ({ agent: null });
    api.me = async () => ({ id: 'r', username: 'root', role: 'root', account_id: null, legacy: false });
    api.listAdminUsers = async () => ({ users: [toAdminUser(rawAdminUser())] });
    api.listAccounts = async () => ({ accounts: [toAccount(rawAccount())] });
    try {
        const result = await adminUsers.render({ id: 'u1' }, ctx);
        const main = textOf(result.main);
        assert.match(main, /alice/);
        assert.match(main, /admin of acme/);
        assert.match(main, /Create user/);
        const detail = textOf(result.detail);
        assert.match(detail, /Change password/);
        assert.match(detail, /Disable/);
        assert.doesNotMatch(detail + main, /password_hash|scrypt/);
    } finally {
        Object.assign(api, original);
    }
});

test('a non-root admin sees an explanation instead of the user list', async () => {
    const original = { me: api.me, listAdminUsers: api.listAdminUsers, getMyAgent: api.getMyAgent };
    api.getMyAgent = async () => ({ agent: toLinkedAgent({ user_id: 'agent-one', token_count: 1, accounts: ['acme'] }) });
    api.me = async () => ({ id: 'u1', username: 'alice', role: 'admin', account_id: 'acme', legacy: false });
    api.listAdminUsers = async () => {
        throw new ApiError(403, 'Forbidden', 'forbidden');
    };
    try {
        const result = await adminUsers.render({ id: null }, ctx);
        const text = textOf(result.main);
        assert.match(text, /managed by root/);
        // an account admin still manages its own agent
        assert.match(text, /My agent/);
        assert.match(text, /agent-one/);
        assert.match(text, /Create my agent token/);
    } finally {
        Object.assign(api, original);
    }
});

test('agent link helpers', () => {
    assert.equal(adminUsers.agentLinkProblem('agent-one'), null);
    assert.match(adminUsers.agentLinkProblem('Bad Id'), /Agent ID/);
    assert.match(adminUsers.agentLinkProblem(''), /Agent ID/);
    const agent = toLinkedAgent({ user_id: 'agent-one', token_count: 2, accounts: ['acme'] });
    assert.equal(adminUsers.agentSummary(agent), 'agent-one \u00b7 2 token(s) \u00b7 acme');
    assert.equal(adminUsers.tokenBlockedReason(agent), null);
    assert.match(adminUsers.tokenBlockedReason(null), /Link an agent first/);
    assert.match(adminUsers.tokenBlockedReason({ ...agent, token_count: 0 }), /no live tokens/);
    assert.match(
        adminUsers.tokenBlockedReason({ ...agent, accounts: ['acme', 'beta'] }),
        /several accounts/,
    );
    assert.throws(() => toLinkedAgent({ user_id: 'x', token_count: 0, accounts: [1] }));
});

test('the link dialog prefills the linked agent and the token is never prefilled', () => {
    const body = dom.document.body;
    adminUsers.linkDialog(() => {}, 'agent-one');
    const input = body.querySelectorAll('input')[0];
    assert.equal(input.value, 'agent-one');
    buttonByText(body, 'Cancel').listeners.click[0]();
    adminUsers.linkDialog(() => {});
    assert.equal(body.querySelectorAll('input')[0].value, '');
    buttonByText(body, 'Cancel').listeners.click[0]();
});

test('the My agent card disables the token button for a multi-account agent', async () => {
    const original = api.getMyAgent;
    api.getMyAgent = async () => ({
        agent: toLinkedAgent({ user_id: 'agent-one', token_count: 2, accounts: ['acme', 'beta'] }),
    });
    try {
        const card = await adminUsers.myAgentCard(ctx);
        assert.equal(buttonByText(card, 'Create my agent token').disabled, true);
        assert.match(textOf(card), /several accounts/);
    } finally {
        api.getMyAgent = original;
    }
});

test('the My agent card shows the link state and disables the token button without one', async () => {
    const original = api.getMyAgent;
    try {
        api.getMyAgent = async () => ({ agent: null });
        const none = textOf(await adminUsers.myAgentCard(ctx));
        assert.match(none, /No agent linked/);
        assert.match(none, /Link agent/);
        assert.match(none, /Link an agent first/);
        api.getMyAgent = async () => ({
            agent: toLinkedAgent({ user_id: 'agent-one', token_count: 1, accounts: ['acme'] }),
        });
        const linked = await adminUsers.myAgentCard(ctx);
        const text = textOf(linked);
        assert.match(text, /agent-one \u00b7 1 token\(s\) \u00b7 acme/);
        assert.match(text, /Change agent/);
        assert.match(text, /Unlink/);
        assert.equal(buttonByText(linked, 'Create my agent token').disabled, false);
        assert.doesNotMatch(text, /mst-/);
    } finally {
        api.getMyAgent = original;
    }
});

after(() => dom.cleanup());
