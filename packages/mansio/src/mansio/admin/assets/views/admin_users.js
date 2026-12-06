// Admin users (route `admin-users`): the people who sign in to this panel.
// Root lists and creates them, disables or enables them, and resets passwords;
// any user changes its own password with the current one. Passwords are typed
// into password inputs and sent once: they are never prefilled, echoed, stored
// or written to the URL, and the inputs are cleared when a dialog closes.

import { ApiError, api } from '../api.js';
import { formatDateTime } from '../format.js';
import { navigate } from '../router.js';
import {
    button,
    card,
    dataTable,
    detailPane,
    el,
    emptyState,
    errorState,
    kvTable,
    modal,
    pageHeader,
    selectField,
    statusPill,
    textField,
    toast,
} from '../ui.js';

export const MIN_PASSWORD_LENGTH = 8;
export const MAX_PASSWORD_LENGTH = 256;
const USERNAME_RE = /^[a-z0-9._-]{3,64}$/;

/** Why a new admin user cannot be submitted, or null. The server checks the same rules. */
export function validateNewUser({ username, password, accountId }) {
    if (!USERNAME_RE.test(username || '')) {
        return 'Username must be 3-64 characters of a-z, 0-9, ".", "_" or "-".';
    }
    if (!accountId) return 'Choose the account this user administers.';
    return passwordProblem(password);
}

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

/** Why a password change cannot be submitted, or null. */
export function validatePasswordChange({ current, next, confirm, needsCurrent }) {
    if (needsCurrent && !current) return 'Enter your current password.';
    const problem = passwordProblem(next);
    if (problem) return problem;
    if (next !== confirm) return 'The new passwords do not match.';
    return null;
}

/** Human label of a role. */
export function roleLabel(user) {
    return user.role === 'root' ? 'root (all accounts)' : `admin of ${user.account_id}`;
}

/** The state an admin user is toggled to. */
export function nextState(user) {
    return user.state === 'active' ? 'disabled' : 'active';
}

/** Whether the signed-in user may disable this one (never root, never itself). */
export function canToggle(user, me) {
    return me.role === 'root' && user.role !== 'root' && user.id !== me.id;
}

/** A password field whose value is cleared by `wipe()`. */
export function passwordField(label, autocomplete) {
    const field = textField({ label, type: 'password' });
    const input = field.querySelector('input');
    input.setAttribute('autocomplete', autocomplete);
    return { field, input, wipe: () => (input.value = '') };
}

function createDialog(accounts, onCreated) {
    const username = textField({ label: 'Username', placeholder: 'alice' });
    const password = passwordField('Password', 'new-password');
    const account = selectField({
        label: 'Account',
        value: accounts[0] || '',
        options: accounts.map((id) => ({ value: id, label: id })),
    });
    let dialog;
    const close = () => {
        password.wipe();
        dialog.close();
    };
    dialog = modal({
        title: 'Create admin user',
        body: [
            username,
            password.field,
            account,
            el('p', {
                className: 'muted',
                text: 'An account admin can sign in, read its own account and manage that account\u2019s agent tokens.',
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
                        username: username.querySelector('input').value.trim(),
                        password: password.input.value,
                        accountId: account.querySelector('select').value,
                    };
                    const problem = validateNewUser(values);
                    if (problem) {
                        toast(problem, 'error');
                        return;
                    }
                    try {
                        await api.createAdminUser(values);
                        close();
                        toast(`Created ${values.username}`);
                        onCreated();
                    } catch (error) {
                        toast(error.message || 'Failed to create user', 'error');
                    }
                },
            },
        ],
    });
    dialog.open();
}

export function passwordDialog(user, me, onChanged) {
    const needsCurrent = user.id === me.id;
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
        title: `Change password for ${user.username}`,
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
                        await api.changeAdminPassword(user.id, {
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

async function toggleState(user, ctx) {
    try {
        await api.setAdminUserState(user.id, nextState(user));
        toast(`${user.username} ${nextState(user) === 'disabled' ? 'disabled' : 'enabled'}`);
        ctx.refresh();
    } catch (error) {
        toast(error.message || 'Failed to change state', 'error');
    }
}

function userDetail(user, me, ctx) {
    const actions = [{ label: 'Change password', icon: 'key', onClick: () => passwordDialog(user, me, () => ctx.refresh()) }];
    if (canToggle(user, me)) {
        actions.push({
            label: user.state === 'active' ? 'Disable' : 'Enable',
            variant: user.state === 'active' ? 'danger' : 'primary',
            icon: user.state === 'active' ? 'alert' : 'check',
            onClick: () => toggleState(user, ctx),
        });
    }
    return detailPane({
        title: user.username,
        subtitle: roleLabel(user),
        actions,
        onClose: () => navigate('admin-users'),
        children: [
            el(
                'div',
                { className: 'detail-section' },
                el('div', { className: 'detail-section-title', text: 'State' }),
                el('div', { className: 'chip-row' }, statusPill(user.state)),
            ),
            el(
                'div',
                { className: 'detail-section' },
                el('div', { className: 'detail-section-title', text: 'Details' }),
                kvTable([
                    ['Role', user.role],
                    ['Account', user.account_id || 'all accounts'],
                    ['Created', formatDateTime(user.created_at)],
                    ['Last sign-in', formatDateTime(user.last_login_at)],
                    ['ID', user.id],
                ]),
            ),
        ],
    });
}

export async function render(route, ctx) {
    let users;
    let me;
    try {
        me = await api.me();
        ({ users } = await api.listAdminUsers());
    } catch (error) {
        const denied = error instanceof ApiError && error.status === 403;
        return {
            main: denied
                ? emptyState('Admin users are managed by root', 'Your account admin role cannot list or create users.')
                : errorState(error, () => ctx.refresh()),
            detail: null,
        };
    }
    let accounts = [];
    try {
        ({ accounts } = await api.listAccounts());
    } catch {
        accounts = [];
    }
    const accountIds = accounts.map((account) => account.account_id);
    const main = el(
        'div',
        {},
        pageHeader('Users', {
            subtitle: `${users.length} admin user(s) \u00b7 signed in as ${me.username || 'root (legacy session)'}`,
            actions: [
                {
                    label: 'Create user',
                    icon: 'plus',
                    variant: 'primary',
                    onClick: () => createDialog(accountIds, () => ctx.refresh()),
                },
            ],
        }),
        card(
            'Admin users',
            dataTable({
                columns: [
                    { label: 'Username', render: (user) => el('span', { className: 'mono', text: user.username }) },
                    { label: 'Role', render: (user) => roleLabel(user) },
                    { label: 'State', render: (user) => statusPill(user.state) },
                    { label: 'Last sign-in', render: (user) => formatDateTime(user.last_login_at) },
                    {
                        label: '',
                        render: (user) =>
                            button({ label: 'Open', onClick: () => ctx.navigate('admin-users', { id: user.id }) }),
                    },
                ],
                rows: users,
                empty: emptyState('No admin users'),
                rowKey: (user) => user.id,
            }),
        ),
    );
    const selected = route.id ? users.find((user) => user.id === route.id) : null;
    return { main, detail: selected ? userDetail(selected, me, ctx) : null };
}
