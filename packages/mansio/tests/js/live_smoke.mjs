// Live smoke for the identity admin UI: drives the real api.js (and its contract
// parsers) against a running AdminServer. Usage: node live_smoke.mjs <url> <password>
// It is run by tests/test_admin_identity_ui.py, not by `node --test`.
import assert from 'node:assert/strict';

import { installDom } from './dom_stub.js';

const [url, password] = process.argv.slice(2);
installDom();
globalThis.window.location = { origin: url };

let cookie = '';
const realFetch = globalThis.fetch;
globalThis.fetch = async (input, init = {}) => {
    const headers = { ...(init.headers || {}) };
    if (cookie) headers.Cookie = cookie;
    const response = await realFetch(input, { ...init, headers });
    const set = response.headers.get('set-cookie');
    if (set) cookie = set.split(';')[0];
    return response;
};

const { api, ApiError } = await import('../../src/mansio/admin/assets/api.js');

const login = await fetch(`${url}/api/login`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ password }),
});
assert.equal(login.status, 200);

const me = await api.me();
assert.equal(me.role, 'root');
assert.equal(me.legacy, false);

// Account keys: the secret is returned once, never listed.
const created = await api.createAccountKey('acme', 'ci');
assert.match(created.secret, /^act-[0-9a-f]{48}$/);
assert.equal(created.key.label, 'ci');
const listed = await api.listAccountKeys('acme');
assert.equal(listed.keys.length, 1);
assert.equal(JSON.stringify(listed).includes(created.secret), false);
const revoked = await api.revokeAccountKey('acme', created.key.id);
assert.equal(revoked.changed, true);
assert.ok((await api.listAccountKeys('acme')).keys[0].revoked_at);

// A loginless account can be created with its first key; rotate and delete it.
const gamma = await api.createAccount({ accountId: 'gamma', displayName: 'Gamma', label: 'first' });
assert.equal(gamma.account.account_id, 'gamma');
assert.match(gamma.secret, /^act-[0-9a-f]{48}$/);
assert.equal(gamma.key.label, 'first');
const gammaRotated = await api.rotateAccountKey('gamma', gamma.key.id);
assert.equal(gammaRotated.key.id, gamma.key.id);
assert.match(gammaRotated.secret, /^act-[0-9a-f]{48}$/);
assert.notEqual(gammaRotated.secret, gamma.secret);
assert.ok((await api.listAccounts()).accounts.some((account) => account.account_id === 'gamma'));
const gammaDeleted = await api.deleteAccount('gamma');
assert.equal(gammaDeleted.deleted, true);
assert.equal(gammaDeleted.keys_deleted, 1);
assert.equal(
    (await api.listAccounts()).accounts.some((account) => account.account_id === 'gamma'),
    false,
);

// Attaching a login to an existing loginless account makes it a panel login.
const made = await api.createAccount({ accountId: 'acme', username: 'alice', password: 'alice-password' });
assert.equal(made.account.role, 'admin');
assert.equal(made.account.account_id, 'acme');
assert.equal(JSON.stringify(made).includes('alice-password'), false);
const accounts = await api.listAccounts();
assert.deepEqual(
    accounts.accounts.filter((a) => a.username !== null).map((a) => a.username).sort(),
    ['alice', 'root'],
);
await api.changeAccountPassword(made.account.account_id, { newPassword: 'another-password' });
await assert.rejects(
    api.changeAccountPassword('root', { newPassword: 'whatever-password', currentPassword: 'wrong' }),
    (error) => error instanceof ApiError && error.status === 403,
);
// Disabling the account stops its login and its tokens; enabling restores both.
assert.equal((await api.setAccountState('acme', 'disable')).account.state, 'disabled');
assert.equal((await api.setAccountState('acme', 'enable')).account.state, 'active');

// Human as agent: link an existing agent, mint a token for it, unlink.
assert.equal((await api.getMyAgent()).agent, null);
const linked = await api.linkMyAgent('agent-one');
assert.equal(linked.agent.user_id, 'agent-one');
assert.deepEqual(linked.agent.accounts, ['acme']);
assert.equal((await api.me()).agent_id, 'agent-one');
const mine = await api.createMyToken('laptop');
assert.match(mine.token.token, /^mst-[0-9a-f]{48}$/);
assert.equal(JSON.stringify(await api.getMyAgent()).includes(mine.token.token), false);
await assert.rejects(
    api.linkMyAgent('no-such-agent'),
    (error) => error instanceof ApiError && error.status === 404,
);
assert.equal((await api.unlinkMyAgent()).changed, true);
assert.equal((await api.getMyAgent()).agent, null);

// Agent roster carries the account and the presence metadata.
const roster = await api.listUsers();
const agent = roster.users.find((u) => u.user_id === 'agent-one');
assert.equal(agent.account_id, 'acme');
assert.equal(agent.presence_metadata.runtime, 'claude');
const detail = await api.getUser('agent-one');
assert.equal(detail.presence_metadata.pid, 4242);
console.log('live smoke ok');
