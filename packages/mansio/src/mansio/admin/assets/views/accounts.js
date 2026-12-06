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
                            : button({
                                  label: 'Revoke',
                                  variant: 'danger',
                                  onClick: () => revokeKey(account, key, () => ctx.refresh()),
                              }),
                },
            ],
            rows: keys,
            empty: emptyState('No keys', 'Create a key to let automation issue agent tokens.'),
            rowKey: (key) => key.id,
        }),
    );
}

async function accountDetail(accountId, ctx) {
    try {
        const { account } = await api.getAccount(accountId);
        const editQuotas = () => quotaDialog(account, () => ctx.refresh());
        return detailPane({
            title: account.display_name || account.account_id,
            subtitle: account.display_name ? account.account_id : 'Account',
            actions: [
                {
                    label: account.state === 'disabled' ? 'Enable' : 'Disable',
                    variant: account.state === 'disabled' ? 'primary' : 'danger',
                    icon: account.state === 'disabled' ? 'check' : 'alert',
                    onClick: () => stateDialog(account, () => ctx.refresh()),
                },
                { label: 'Edit quotas', icon: 'settings', onClick: editQuotas },
            ],
            onClose: () => navigate('accounts'),
            children: [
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
                                      el('strong', { className: 'mono', text: account.account_id }),
                                      account.display_name
                                          ? el('div', { className: 'muted', text: account.display_name })
                                          : null,
                                  ),
                          },
                          { label: 'State', render: (account) => statusPill(account.state) },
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
            )} tokens`,
            actions: [{ icon: 'refresh', ariaLabel: 'Refresh accounts', onClick: () => ctx.refresh() }],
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
        detail: route.id ? await accountDetail(route.id, ctx) : null,
    };
}
