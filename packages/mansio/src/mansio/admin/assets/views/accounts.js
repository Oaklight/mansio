// Accounts: filterable list with state and quota controls in the detail pane.

import { ApiError, api } from '../api.js';
import { formatCount, formatDateTime } from '../format.js';
import { navigate } from '../router.js';
import {
    button,
    card,
    confirmAction,
    dataTable,
    detailPane,
    el,
    emptyState,
    errorState,
    kvTable,
    modal,
    pageHeader,
    searchField,
    selectField,
    statusPill,
    textField,
    toast,
    toolbar,
} from '../ui.js';
import { revealToken } from './tokens.js';

// An account is the panel login: the same row carries the tenant settings and
// one username/password. Root is the account `root`; it has no account id in
// the principal, so it is never scoped.

export const MIN_PASSWORD_LENGTH = 8;
export const MAX_PASSWORD_LENGTH = 256;
const USERNAME_RE = /^[a-z0-9._-]{3,64}$/;
const ACCOUNT_ID_RE = /^[a-z0-9][a-z0-9-]{1,62}[a-z0-9]$/;

/** Why a password is unacceptable, or null. */
export function passwordProblem(password) {
    if (typeof password !== 'string' || password.length < MIN_PASSWORD_LENGTH) {
        return `Password must be at least ${MIN_PASSWORD_LENGTH} characters.`;
    }
    if (password.length > MAX_PASSWORD_LENGTH) {
        return `Password must be at most ${MAX_PASSWORD_LENGTH} characters.`;
    }
    return null;
}

/** Why a new account cannot be submitted, or null. The server checks the same rules. */
export function validateNewAccount({ accountId, username, password }) {
    if (!ACCOUNT_ID_RE.test(accountId || '')) {
        return 'Account ID must be 3-64 chars, lowercase letters, digits and hyphens.';
    }
    if (!USERNAME_RE.test(username || '')) {
        return 'Username must be 3-64 characters of a-z, 0-9, ".", "_" or "-".';
    }
    return passwordProblem(password);
}

/** Why a password change cannot be submitted, or null. */
export function validatePasswordChange({ current, next, confirm, needsCurrent }) {
    if (needsCurrent && !current) return 'Enter your current password.';
    const problem = passwordProblem(next);
    if (problem) return problem;
    if (next !== confirm) return 'The new passwords do not match.';
    return null;
}

/** Human label of an account's role. */
export function roleLabel(account) {
    return account.role === 'root' ? 'root (all accounts)' : 'admin (this account)';
}

/** Whether the signed-in account may disable this one (never root, never itself). */
export function canToggle(account, me) {
    return me.role === 'root' && account.role !== 'root';
}

/** A password field whose value is cleared by `wipe()`. */
export function passwordField(label, autocomplete) {
    const field = textField({ label, type: 'password' });
    const input = field.querySelector('input');
    input.setAttribute('autocomplete', autocomplete);
    return { field, input, wipe: () => (input.value = '') };
}

const AGENT_ID_RE = /^[a-z0-9][a-z0-9-]{1,62}[a-z0-9]$/;

/** Why an agent id cannot be submitted, or null. The server checks ownership. */
export function agentLinkProblem(userId) {
    return AGENT_ID_RE.test(userId || '')
        ? null
        : 'Agent ID must be 3-64 chars, lowercase letters, digits and hyphens.';
}

/** One line describing a linked agent. */
export function agentSummary(agent) {
    const accounts = agent.accounts.length ? agent.accounts.join(', ') : 'no account';
    return `${agent.user_id} · ${agent.token_count} token(s) · ${accounts}`;
}

/** Why "create my agent token" is unavailable, or null. */
export function tokenBlockedReason(agent) {
    if (!agent) return 'Link an agent first.';
    if (agent.token_count === 0) return 'The linked agent has no live tokens; ask root.';
    if (agent.accounts.length !== 1) {
        return 'The linked agent has tokens in several accounts; a token cannot be issued for it.';
    }
    return null;
}

export function linkDialog(onLinked, current = '') {
    const userId = textField({ label: 'Agent ID', placeholder: 'agent-alice', value: current });
    let dialog;
    dialog = modal({
        title: 'Link my agent',
        body: [
            userId,
            el('p', {
                className: 'muted',
                text: 'You can link only an agent that already belongs to your account. Root creates new agents.',
            }),
        ],
        actions: [
            { label: 'Cancel', onClick: () => dialog.close() },
            {
                label: 'Link',
                variant: 'primary',
                onClick: async () => {
                    const id = userId.querySelector('input').value.trim();
                    const problem = agentLinkProblem(id);
                    if (problem) {
                        toast(problem, 'error');
                        return;
                    }
                    try {
                        const result = await api.linkMyAgent(id);
                        dialog.close();
                        if (result.audit_error) {
                            toast(`Linked, but audit failed: ${result.audit_error}`, 'error');
                        } else {
                            toast(result.changed ? `Linked ${id}` : `${id} is already linked`);
                        }
                        onLinked();
                    } catch (error) {
                        toast(error.message || 'Failed to link agent', 'error');
                    }
                },
            },
        ],
    });
    dialog.open();
}

async function createMyToken(agent, ctx) {
    try {
        const result = await api.createMyToken('');
        revealToken(result.token.token, `Token for ${agent.user_id}`);
        ctx.refresh();
    } catch (error) {
        toast(error.message || 'Failed to create token', 'error');
    }
}

async function unlinkAgent(agent, ctx) {
    const confirmed = await confirmAction(`Unlink ${agent.user_id}? Its tokens keep working.`, {
        title: 'Unlink agent',
        confirmLabel: 'Unlink',
    });
    if (!confirmed) return;
    try {
        const result = await api.unlinkMyAgent();
        if (result.audit_error) {
            toast(`Unlinked, but audit failed: ${result.audit_error}`, 'error');
        } else {
            toast('Agent unlinked');
        }
        ctx.refresh();
    } catch (error) {
        toast(error.message || 'Failed to unlink agent', 'error');
    }
}

/** The "My agent" card: the linked agent, link/unlink and a token for it. */
export async function myAgentCard(ctx) {
    let agent = null;
    try {
        ({ agent } = await api.getMyAgent());
    } catch (error) {
        return card('My agent', el('p', { className: 'muted', text: error.message }));
    }
    const blocked = tokenBlockedReason(agent);
    return card(
        'My agent',
        [
            agent
                ? el('p', { className: 'mono', text: agentSummary(agent) })
                : el('p', { className: 'muted', text: 'No agent linked.' }),
            el(
                'div',
                { className: 'chip-row' },
                button({
                    label: agent ? 'Change agent' : 'Link agent',
                    onClick: () => linkDialog(() => ctx.refresh(), agent ? agent.user_id : ''),
                }),
                agent ? button({ label: 'Unlink', onClick: () => unlinkAgent(agent, ctx) }) : null,
                button({
                    label: 'Create my agent token',
                    variant: 'primary',
                    disabled: blocked !== null,
                    onClick: () => createMyToken(agent, ctx),
                }),
            ),
            blocked ? el('p', { className: 'muted', text: blocked }) : null,
        ],
    );
}

const filters = { search: '', state: 'all' };

const QUOTA_FIELDS = [
    { key: 'max_tokens', label: 'Max tokens', hint: 'Account-wide token limit' },
    { key: 'max_owned_channels', label: 'Max owned channels', hint: 'Channels the account may own' },
    { key: 'max_publish_per_minute', label: 'Publish rate', hint: 'Messages per minute' },
];

export function accountMatches(account, query = filters) {
    if (query.state !== 'all' && account.state !== query.state) return false;
    const search = query.search.trim().toLowerCase();
    if (!search) return true;
    return (
        account.account_id.toLowerCase().includes(search) ||
        account.display_name.toLowerCase().includes(search)
    );
}

export function quotaSummary(account) {
    const values = [
        ['tokens', account.max_tokens],
        ['channels', account.max_owned_channels],
        ['publish/min', account.max_publish_per_minute],
    ];
    const limited = values.filter(([, value]) => value !== null);
    if (!limited.length) return 'Unlimited';
    return limited.map(([label, value]) => `${label} ${formatCount(value)}`).join(' · ');
}

export function quotaInputValue(value) {
    return value === null || value === undefined ? '' : String(value);
}

export function parseQuotaInput(value, key) {
    const text = String(value ?? '').trim();
    if (!text) return null;
    if (!/^\d+$/.test(text)) {
        throw new Error(`${key} must be a non-negative integer or blank for unlimited`);
    }
    const parsed = Number(text);
    if (!Number.isSafeInteger(parsed)) {
        throw new Error(`${key} is too large`);
    }
    return parsed;
}

export async function changeAccountState(accountId, action, options = {}, client = api) {
    return client.setAccountState(accountId, action, options);
}

export async function changeAccountQuota(accountId, limits, client = api) {
    return client.setAccountQuota(accountId, limits);
}

function createAccountDialog(onCreated) {
    const accountId = textField({ label: 'Account ID', placeholder: 'acme' });
    const username = textField({ label: 'Login username', placeholder: 'alice' });
    const password = passwordField('Password', 'new-password');
    let dialog;
    const close = () => {
        password.wipe();
        dialog.close();
    };
    dialog = modal({
        title: 'Create account',
        body: [
            accountId,
            username,
            password.field,
            el('p', {
                className: 'muted',
                text: 'An account is a panel login and a tenant: it owns agents and their tokens, holds the quotas and signs in with the username and password.',
            }),
        ],
        onClose: () => password.wipe(),
        actions: [
            { label: 'Cancel', onClick: close },
            {
                label: 'Create',
                variant: 'primary',
                onClick: async () => {
                    const values = {
                        accountId: accountId.querySelector('input').value.trim(),
                        username: username.querySelector('input').value.trim(),
                        password: password.input.value,
                    };
                    const problem = validateNewAccount(values);
                    if (problem) {
                        toast(problem, 'error');
                        return;
                    }
                    try {
                        await api.createAccount(values);
                        close();
                        toast(`Created ${values.accountId}`);
                        onCreated();
                    } catch (error) {
                        toast(error.message || 'Failed to create account', 'error');
                    }
                },
            },
        ],
    });
    dialog.open();
}

export function passwordDialog(account, me, onChanged) {
    const needsCurrent = me.account_id === account.account_id;
    const current = needsCurrent ? passwordField('Current password', 'current-password') : null;
    const next = passwordField('New password', 'new-password');
    const confirm = passwordField('Confirm new password', 'new-password');
    const wipeAll = () => [current, next, confirm].forEach((field) => field && field.wipe());
    let dialog;
    const close = () => {
        wipeAll();
        dialog.close();
    };
    dialog = modal({
        title: `Change password for ${account.username}`,
        body: [current ? current.field : null, next.field, confirm.field],
        onClose: wipeAll,
        actions: [
            { label: 'Cancel', onClick: close },
            {
                label: 'Change password',
                variant: 'primary',
                onClick: async () => {
                    const values = {
                        current: current ? current.input.value : '',
                        next: next.input.value,
                        confirm: confirm.input.value,
                        needsCurrent,
                    };
                    const problem = validatePasswordChange(values);
                    if (problem) {
                        toast(problem, 'error');
                        return;
                    }
                    try {
                        await api.changeAccountPassword(account.account_id, {
                            newPassword: values.next,
                            currentPassword: needsCurrent ? values.current : null,
                        });
                        close();
                        toast('Password changed');
                        onChanged();
                    } catch (error) {
                        toast(error.message || 'Failed to change password', 'error');
                    }
                },
            },
        ],
    });
    dialog.open();
}

function stateDialog(account, onChanged) {
    const next = account.state === 'disabled' ? 'enable' : 'disable';
    const reason = textField({
        label: 'Reason (optional)',
        value: next === 'disable' ? account.state_reason : '',
        placeholder: 'Why is this account changing state?',
    });
    const dryRun = el('input', { type: 'checkbox' });
    let dialog;
    dialog = modal({
        title: `${next === 'disable' ? 'Disable' : 'Enable'} ${account.account_id}`,
        body: [
            el('p', {
                className: 'muted',
                text:
                    next === 'disable'
                        ? `${formatCount(account.token_count)} token(s) will stop validating immediately.`
                        : `${formatCount(account.token_count)} token(s) will resume validating.`,
            }),
            reason,
            el('label', { className: 'checkbox-field' }, dryRun, 'Dry run — report the effect without changing anything'),
        ],
        actions: [
            { label: 'Cancel', onClick: () => dialog.close() },
            {
                label: next === 'disable' ? 'Disable' : 'Enable',
                variant: next === 'disable' ? 'danger' : 'primary',
                onClick: async () => {
                    const value = reason.querySelector('input').value.trim();
                    if (value.length > 500) {
                        toast('Reason must be at most 500 characters', 'error');
                        return;
                    }
                    try {
                        const result = await changeAccountState(account.account_id, next, {
                            reason: value,
                            dryRun: dryRun.checked,
                        });
                        dialog.close();
                        if (result.audit_error) {
                            toast(`Applied, but audit failed: ${result.audit_error}`, 'error');
                        } else if (result.dry_run) {
                            toast(
                                result.changed
                                    ? `Dry run: ${next} would affect ${formatCount(result.tokens_affected)} token(s)`
                                    : `Dry run: ${account.account_id} is already ${result.state}`,
                            );
                        } else {
                            toast(
                                result.changed
                                    ? `Account ${next}d`
                                    : `Account is already ${result.state}`,
                            );
                        }
                        if (!result.dry_run) onChanged();
                    } catch (error) {
                        toast(error.message || `Failed to ${next} account`, 'error');
                    }
                },
            },
        ],
    });
    dialog.open();
}

function quotaDialog(account, onChanged) {
    const fields = QUOTA_FIELDS.map((field) => ({
        ...field,
        node: textField({
            label: field.label,
            value: quotaInputValue(account[field.key]),
            placeholder: 'Unlimited',
            type: 'number',
        }),
    }));
    let dialog;
    dialog = modal({
        title: `Edit quotas for ${account.account_id}`,
        body: [
            el('p', {
                className: 'muted',
                text: 'Leave a field blank for unlimited. Lowering a quota never deletes existing records.',
            }),
            ...fields.map((field) => field.node),
        ],
        actions: [
            { label: 'Cancel', onClick: () => dialog.close() },
            {
                label: 'Save quotas',
                variant: 'primary',
                onClick: async () => {
                    const limits = {};
                    try {
                        for (const field of fields) {
                            limits[field.key] = parseQuotaInput(
                                field.node.querySelector('input').value,
                                field.key,
                            );
                        }
                    } catch (error) {
                        toast(error.message, 'error');
                        return;
                    }
                    try {
                        const result = await changeAccountQuota(account.account_id, limits);
                        dialog.close();
                        if (result.audit_error) {
                            toast(`Applied, but audit failed: ${result.audit_error}`, 'error');
                        } else {
                            toast(result.changed ? 'Quotas updated' : 'Quotas unchanged');
                        }
                        if (result.changed) onChanged();
                    } catch (error) {
                        toast(error.message || 'Failed to update quotas', 'error');
                    }
                },
            },
        ],
    });
    dialog.open();
}

/** State label of an account key row. */
export function keyState(key) {
    return key.revoked_at ? 'revoked' : 'active';
}

/** Keys that can still authenticate. */
export function activeKeys(keys) {
    return keys.filter((key) => !key.revoked_at);
}

/** Why a new key cannot be created, or null. The server enforces the same cap. */
export const MAX_ACTIVE_KEYS = 3;

export function keyCreateBlockedReason(keys) {
    return activeKeys(keys).length >= MAX_ACTIVE_KEYS
        ? `An account can have at most ${MAX_ACTIVE_KEYS} active keys; revoke one first.`
        : null;
}

function createKeyDialog(account, onCreated) {
    const label = textField({ label: 'Label', placeholder: 'ci-automation' });
    let dialog;
    dialog = modal({
        title: `New account key for ${account.account_id}`,
        body: [
            label,
            el('p', {
                className: 'muted',
                text: 'An account key can issue, list and revoke this account\u2019s agent tokens, and nothing else.',
            }),
        ],
        actions: [
            { label: 'Cancel', onClick: () => dialog.close() },
            {
                label: 'Create key',
                variant: 'primary',
                onClick: async () => {
                    try {
                        const result = await api.createAccountKey(
                            account.account_id,
                            label.querySelector('input').value.trim(),
                        );
                        dialog.close();
                        revealToken(result.secret, `Account key ${result.key.key_prefix}\u2026`, {
                            title: 'Account key created',
                            noun: 'key',
                        });
                        onCreated();
                    } catch (error) {
                        toast(error.message || 'Failed to create key', 'error');
                    }
                },
            },
        ],
    });
    dialog.open();
}

async function revokeKey(account, key, onRevoked) {
    const confirmed = await confirmAction(
        `Revoke key ${key.key_prefix}\u2026${key.label ? ` (${key.label})` : ''}? Automation using it stops working at once.`,
        { title: 'Revoke account key', confirmLabel: 'Revoke' },
    );
    if (!confirmed) return;
    try {
        await api.revokeAccountKey(account.account_id, key.id);
        toast('Key revoked');
        onRevoked();
    } catch (error) {
        toast(error.message || 'Failed to revoke key', 'error');
    }
}

async function rotateKey(account, key, onRotated) {
    const confirmed = await confirmAction(
        `Rotate key ${key.key_prefix}\u2026${key.label ? ` (${key.label})` : ''}? The old secret stops working at once.`,
        { title: 'Rotate account key', confirmLabel: 'Rotate' },
    );
    if (!confirmed) return;
    try {
        const result = await api.rotateAccountKey(account.account_id, key.id);
        revealToken(result.secret, `Rotated key ${result.key.key_prefix}\u2026`, {
            title: 'Account key rotated',
            noun: 'key',
        });
        onRotated();
    } catch (error) {
        toast(error.message || 'Failed to rotate key', 'error');
    }
}

async function deleteAccount(account, ctx) {
    const remaining = formatCount(account.token_count);
    const message = account.token_count
        ? `Account ${account.account_id} still has ${remaining} agent token(s). Deleting it will disable the account instead and leave those tokens in place. Continue?`
        : `Delete account ${account.account_id}? Its account keys and panel login are removed. Agent history is never deleted.`;
    const confirmed = await confirmAction(message, {
        title: 'Delete account',
        confirmLabel: account.token_count ? 'Disable instead' : 'Delete account',
    });
    if (!confirmed) return;
    try {
        const result = await api.deleteAccount(account.account_id);
        if (result.audit_error) {
            toast(`Changed, but audit failed: ${result.audit_error}`, 'error');
        }
        if (result.deleted) {
            toast(`Account ${account.account_id} deleted`);
            ctx.navigate('accounts');
            return;
        }
        toast(
            `Account disabled: ${formatCount(result.tokens_affected)} agent token(s) remain.`,
            'error',
        );
        ctx.refresh();
    } catch (error) {
        toast(error.message || 'Failed to delete account', 'error');
    }
}

/**
 * The "Account keys" section of the detail pane. Keys are root-only: a 403
 * means the signed-in admin is bound to an account, which sees no key list.
 */
export async function keysSection(account, ctx) {
    let keys;
    try {
        ({ keys } = await api.listAccountKeys(account.account_id));
    } catch (error) {
        const denied = error instanceof ApiError && error.status === 403;
        return el(
            'div',
            { className: 'detail-section' },
            el('div', { className: 'detail-section-title', text: 'Account keys' }),
            el('p', {
                className: 'muted',
                text: denied ? 'Account keys are managed by the root admin.' : error.message,
            }),
        );
    }
    const blocked = keyCreateBlockedReason(keys);
    return el(
        'div',
        { className: 'detail-section' },
        el(
            'div',
            { className: 'detail-section-title' },
            el('span', { text: `Account keys (${activeKeys(keys).length} active)` }),
            button({
                label: 'New key',
                variant: 'ghost',
                icon: 'plus',
                disabled: blocked !== null,
                onClick: () => createKeyDialog(account, () => ctx.refresh()),
            }),
        ),
        blocked ? el('p', { className: 'muted', text: blocked }) : null,
        dataTable({
            columns: [
                { label: 'Key', render: (key) => el('span', { className: 'mono', text: `${key.key_prefix}\u2026` }) },
                { label: 'Label', render: (key) => key.label || '\u2014' },
                { label: 'State', render: (key) => statusPill(keyState(key)) },
                { label: 'Created', render: (key) => formatDateTime(key.created_at) },
                { label: 'Last used', render: (key) => formatDateTime(key.last_used_at) },
                {
                    label: '',
                    render: (key) =>
                        key.revoked_at
                            ? null
                            : el(
                                  'div',
                                  { className: 'chip-row' },
                                  button({
                                      label: 'Rotate',
                                      onClick: () => rotateKey(account, key, () => ctx.refresh()),
                                  }),
                                  button({
                                      label: 'Revoke',
                                      variant: 'danger',
                                      onClick: () => revokeKey(account, key, () => ctx.refresh()),
                                  }),
                              ),
                },
            ],
            rows: keys,
            empty: emptyState('No keys', 'Create a key to let automation issue agent tokens.'),
            rowKey: (key) => key.id,
        }),
    );
}

async function accountDetail(accountId, ctx, me) {
    try {
        const { account } = await api.getAccount(accountId);
        const editQuotas = () => quotaDialog(account, () => ctx.refresh());
        const actions = [{ label: 'Edit quotas', icon: 'settings', onClick: editQuotas }];
        if (canToggle(account, me)) {
            actions.push({
                label: account.state === 'disabled' ? 'Enable' : 'Disable',
                variant: account.state === 'disabled' ? 'primary' : 'danger',
                icon: account.state === 'disabled' ? 'check' : 'alert',
                onClick: () => stateDialog(account, () => ctx.refresh()),
            });
        }
        if (account.username) {
            actions.push({
                label: 'Change password',
                icon: 'key',
                onClick: () => passwordDialog(account, me, () => ctx.refresh()),
            });
        }
        if (me && me.role === 'root' && account.account_id !== 'root') {
            actions.push({
                label: 'Delete account',
                variant: 'danger',
                icon: 'trash',
                onClick: () => deleteAccount(account, ctx),
            });
        }
        return detailPane({
            title: account.display_name || account.account_id,
            subtitle: account.display_name ? account.account_id : 'Account',
            actions,
            onClose: () => navigate('accounts'),
            children: [
                el(
                    'div',
                    { className: 'detail-section' },
                    el('div', { className: 'detail-section-title', text: 'Login' }),
                    account.username
                        ? kvTable([
                              ['Username', account.username],
                              ['Role', roleLabel(account)],
                              ['Last sign-in', formatDateTime(account.last_login_at)],
                          ])
                        : el('p', {
                              className: 'muted',
                              text: 'This account has no panel login; it exists for its agents and tokens.',
                          }),
                ),
                me.account_id && me.role !== 'root' ? await myAgentCard(ctx) : null,
                el(
                    'div',
                    { className: 'detail-section' },
                    el('div', { className: 'detail-section-title', text: 'State' }),
                    el(
                        'div',
                        { className: 'chip-row' },
                        statusPill(account.state),
                        account.state_reason
                            ? el('span', { className: 'muted', text: account.state_reason })
                            : null,
                    ),
                ),
                el(
                    'div',
                    { className: 'detail-section' },
                    el('div', { className: 'detail-section-title', text: 'Summary' }),
                    kvTable([
                        ['Users', formatCount(account.user_count)],
                        ['Tokens', formatCount(account.token_count)],
                        ['Created', formatDateTime(account.created_at)],
                        ['State changed', formatDateTime(account.state_changed_at)],
                        ['State changed by', account.state_changed_by || '—'],
                        ['Updated', formatDateTime(account.updated_at)],
                    ]),
                ),
                el(
                    'div',
                    { className: 'detail-section' },
                    el(
                        'div',
                        { className: 'detail-section-title' },
                        el('span', { text: 'Quotas' }),
                        button({ label: 'Edit', variant: 'ghost', onClick: editQuotas }),
                    ),
                    kvTable(
                        QUOTA_FIELDS.map((field) => [
                            field.label,
                            account[field.key] === null ? 'Unlimited' : formatCount(account[field.key]),
                        ]),
                    ),
                    el('p', {
                        className: 'muted',
                        text: 'Publish rate is measured in messages per minute. Blank means unlimited.',
                    }),
                ),
                await keysSection(account, ctx),
            ],
        });
    } catch (error) {
        return detailPane({
            title: accountId,
            onClose: () => navigate('accounts'),
            children: errorState(error, () => ctx.refresh()),
        });
    }
}

export async function render(route, ctx) {
    let accounts;
    let me;
    try {
        me = await api.me();
    } catch (error) {
        return { main: errorState(error, () => ctx.refresh()), detail: null };
    }
    try {
        ({ accounts } = await api.listAccounts());
    } catch (error) {
        return { main: errorState(error, () => ctx.refresh()), detail: null };
    }
    const results = el('div', {});
    const renderResults = () => {
        const filtered = accounts.filter((account) => accountMatches(account));
        results.replaceChildren(
            filtered.length
                ? dataTable({
                      columns: [
                          {
                              label: 'Account',
                              render: (account) =>
                                  el(
                                      'div',
                                      {},
                                      el(
                                          'div',
                                          {},
                                          el('strong', { className: 'mono', text: account.account_id }),
                                          account.role === 'root' ? statusPill('root') : null,
                                      ),
                                      account.display_name
                                          ? el('div', { className: 'muted', text: account.display_name })
                                          : null,
                                  ),
                          },
                          { label: 'State', render: (account) => statusPill(account.state) },
                          {
                              label: 'Login',
                              render: (account) =>
                                  account.username
                                      ? el('span', { className: 'mono', text: account.username })
                                      : el('span', { className: 'muted', text: '—' }),
                          },
                          { label: 'Users', className: 'num', render: (account) => formatCount(account.user_count) },
                          { label: 'Tokens', className: 'num', render: (account) => formatCount(account.token_count) },
                          { label: 'Quotas', render: (account) => quotaSummary(account) },
                          { label: 'Updated', render: (account) => formatDateTime(account.updated_at) },
                          {
                              label: '',
                              render: (account) =>
                                  button({
                                      label: 'Open',
                                      onClick: () => ctx.navigate('accounts', { id: account.account_id }),
                                  }),
                          },
                      ],
                      rows: filtered,
                      empty: emptyState('No accounts match', 'Adjust the filters or create a token for an agent.'),
                      rowKey: (account) => account.account_id,
                  })
                : emptyState('No accounts found', 'Accounts appear when an agent token is created.'),
        );
    };
    renderResults();

    const main = el(
        'div',
        {},
        pageHeader('Accounts', {
            subtitle: `${accounts.length} accounts · ${formatCount(
                accounts.reduce((total, account) => total + account.token_count, 0),
            )} tokens · signed in as ${me.username || 'root (legacy session)'}`,
            actions: [
                ...(me.role === 'root' && !me.legacy
                    ? [
                          {
                              label: 'Create account',
                              icon: 'plus',
                              variant: 'primary',
                              onClick: () => createAccountDialog(() => ctx.refresh()),
                          },
                      ]
                    : []),
                { icon: 'refresh', ariaLabel: 'Refresh accounts', onClick: () => ctx.refresh() },
            ],
        }),
        toolbar([
            searchField({
                placeholder: 'Search account ID or name…',
                value: filters.search,
                onInput: (value) => {
                    filters.search = value;
                    renderResults();
                },
            }),
            selectField({
                label: 'State',
                value: filters.state,
                options: [
                    { value: 'all', label: 'All states' },
                    { value: 'active', label: 'Active' },
                    { value: 'disabled', label: 'Disabled' },
                ],
                onChange: (value) => {
                    filters.state = value;
                    renderResults();
                },
            }),
        ]),
        card('All accounts', results),
    );

    return {
        main,
        detail: route.id ? await accountDetail(route.id, ctx, me) : null,
    };
}
