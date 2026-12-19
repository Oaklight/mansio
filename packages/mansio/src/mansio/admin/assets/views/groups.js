// Groups: account-filtered ACL groups with create/delete and member controls.

import { api } from '../api.js';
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
    textField,
    toast,
    toolbar,
} from '../ui.js';

const filters = { accountId: '', search: '' };

export function filterGroups(groups, query = filters) {
    const search = query.search.trim().toLowerCase();
    return groups.filter((group) => {
        if (query.accountId && group.account_id !== query.accountId) return false;
        if (!search) return true;
        return (
            group.group_id.toLowerCase().includes(search) ||
            group.account_id.toLowerCase().includes(search) ||
            group.name.toLowerCase().includes(search)
        );
    });
}

export function groupMembers(group) {
    return group.members || [];
}

export async function createGroupRecord(group, client = api) {
    return client.createGroup(group);
}

export async function deleteGroupRecord(groupId, client = api) {
    return client.deleteGroup(groupId);
}

export async function addMemberRecord(groupId, userId, client = api) {
    return client.addGroupMember(groupId, userId);
}

export async function removeMemberRecord(groupId, userId, client = api) {
    return client.removeGroupMember(groupId, userId);
}

function accountOptions(accounts) {
    return accounts.map((account) => ({
        value: account.account_id,
        label: account.display_name
            ? `${account.account_id} — ${account.display_name}`
            : account.account_id,
    }));
}

function createDialog(accounts, onCreated) {
    const groupId = textField({ label: 'Group ID', placeholder: 'team-builders' });
    const account = selectField({
        label: 'Account',
        options: accountOptions(accounts),
        value: accounts[0] ? accounts[0].account_id : '',
    });
    const name = textField({ label: 'Display name (optional)', placeholder: 'Builders' });
    let dialog;
    dialog = modal({
        title: 'Create group',
        body: [
            groupId,
            account,
            name,
            el('p', {
                className: 'muted',
                text: 'Group and account IDs are 3–64 lowercase letters, digits, or hyphens.',
            }),
        ],
        actions: [
            { label: 'Cancel', onClick: () => dialog.close() },
            {
                label: 'Create group',
                variant: 'primary',
                onClick: async () => {
                    const id = groupId.querySelector('input').value.trim();
                    const accountId = account.querySelector('select').value;
                    if (!id || !accountId) {
                        toast('Group ID and account are required', 'error');
                        return;
                    }
                    try {
                        const result = await createGroupRecord({
                            groupId: id,
                            accountId,
                            name: name.querySelector('input').value.trim(),
                        });
                        dialog.close();
                        if (result.audit_error) {
                            toast(`Created, but audit failed: ${result.audit_error}`, 'error');
                        } else {
                            toast('Group created');
                        }
                        onCreated(result.group.group_id);
                    } catch (error) {
                        toast(error.message || 'Failed to create group', 'error');
                    }
                },
            },
        ],
    });
    dialog.open();
}

function addMemberDialog(group, onChanged) {
    const userId = textField({ label: 'User ID', placeholder: 'agent-alice' });
    let dialog;
    dialog = modal({
        title: `Add member to ${group.group_id}`,
        body: [
            userId,
            el('p', {
                className: 'muted',
                text: `The user must have a token in account ${group.account_id}.`,
            }),
        ],
        actions: [
            { label: 'Cancel', onClick: () => dialog.close() },
            {
                label: 'Add member',
                variant: 'primary',
                onClick: async () => {
                    const id = userId.querySelector('input').value.trim();
                    if (!id) {
                        toast('User ID is required', 'error');
                        return;
                    }
                    try {
                        const result = await addMemberRecord(group.group_id, id);
                        dialog.close();
                        if (result.audit_error) {
                            toast(`Added, but audit failed: ${result.audit_error}`, 'error');
                        } else {
                            toast(result.changed ? 'Member added' : 'User is already a member');
                        }
                        if (result.changed) onChanged();
                    } catch (error) {
                        toast(error.message || 'Failed to add member', 'error');
                    }
                },
            },
        ],
    });
    dialog.open();
}

async function groupDetail(groupId, ctx) {
    try {
        const { group } = await api.getGroup(groupId);
        const members = groupMembers(group);
        const removeMember = async (userId) => {
            const confirmed = await confirmAction(
                `Remove ${userId} from ${group.group_id}? ACL access granted through this group ends immediately.`,
                { title: 'Remove group member', confirmLabel: 'Remove' },
            );
            if (!confirmed) return;
            try {
                const result = await removeMemberRecord(group.group_id, userId);
                if (result.audit_error) {
                    toast(`Removed, but audit failed: ${result.audit_error}`, 'error');
                } else {
                    toast(result.changed ? 'Member removed' : 'User was not a member');
                }
                if (result.changed) ctx.refresh();
            } catch (error) {
                toast(error.message || 'Failed to remove member', 'error');
            }
        };
        const removeGroup = async () => {
            const confirmed = await confirmAction(
                `Delete ${group.group_id}? ${formatCount(group.member_count)} member(s) and every group ACL entry will be removed.`,
                { title: 'Delete group', confirmLabel: 'Delete group' },
            );
            if (!confirmed) return;
            try {
                const result = await deleteGroupRecord(group.group_id);
                if (result.audit_error) {
                    toast(`Deleted, but audit failed: ${result.audit_error}`, 'error');
                } else {
                    toast(
                        `Group deleted (${formatCount(result.members_removed)} members, ${formatCount(
                            result.acl_entries_removed,
                        )} ACL entries)`,
                    );
                }
                navigate('groups');
            } catch (error) {
                toast(error.message || 'Failed to delete group', 'error');
            }
        };
        return detailPane({
            title: group.group_id,
            subtitle: group.name || 'Group',
            actions: [
                {
                    label: 'Add member',
                    icon: 'plus',
                    variant: 'primary',
                    onClick: () => addMemberDialog(group, () => ctx.refresh()),
                },
                { label: 'Delete group', icon: 'trash', variant: 'danger', onClick: removeGroup },
            ],
            onClose: () => navigate('groups'),
            children: [
                el(
                    'div',
                    { className: 'detail-section' },
                    el('div', { className: 'detail-section-title', text: 'Group' }),
                    kvTable([
                        ['Group ID', group.group_id],
                        ['Account', group.account_id],
                        ['Display name', group.name || '—'],
                        ['Members', formatCount(group.member_count)],
                        ['Created', formatDateTime(group.created_at)],
                        ['Created by', group.created_by || '—'],
                    ]),
                ),
                el(
                    'div',
                    { className: 'detail-section' },
                    el(
                        'div',
                        { className: 'detail-section-title' },
                        el('span', { text: `Members (${members.length})` }),
                        button({
                            label: 'Add',
                            icon: 'plus',
                            variant: 'ghost',
                            onClick: () => addMemberDialog(group, () => ctx.refresh()),
                        }),
                    ),
                    members.length
                        ? dataTable({
                              columns: [
                                  {
                                      label: 'User',
                                      render: (userId) => el('span', { className: 'mono', text: userId }),
                                  },
                                  {
                                      label: '',
                                      render: (userId) =>
                                          button({
                                              label: 'Remove',
                                              variant: 'danger',
                                              icon: 'trash',
                                              onClick: () => removeMember(userId),
                                          }),
                                  },
                              ],
                              rows: members,
                              rowKey: (userId) => userId,
                          })
                        : emptyState('No members', 'Add a user with a token in this account.'),
                ),
            ],
        });
    } catch (error) {
        return detailPane({
            title: groupId,
            onClose: () => navigate('groups'),
            children: errorState(error, () => ctx.refresh()),
        });
    }
}

export async function render(route, ctx) {
    let accounts;
    let groups;
    try {
        const [accountData, groupData] = await Promise.all([
            api.listAccounts(),
            api.listGroups({ accountId: filters.accountId || null }),
        ]);
        accounts = accountData.accounts;
        groups = groupData.groups;
    } catch (error) {
        return { main: errorState(error, () => ctx.refresh()), detail: null };
    }

    const results = el('div', {});
    const renderResults = () => {
        const filtered = filterGroups(groups);
        results.replaceChildren(
            filtered.length
                ? dataTable({
                      columns: [
                          {
                              label: 'Group',
                              render: (group) =>
                                  el(
                                      'div',
                                      {},
                                      el('strong', { className: 'mono', text: group.group_id }),
                                      group.name ? el('div', { className: 'muted', text: group.name }) : null,
                                  ),
                          },
                          {
                              label: 'Account',
                              render: (group) => el('span', { className: 'mono', text: group.account_id }),
                          },
                          { label: 'Members', className: 'num', render: (group) => formatCount(group.member_count) },
                          { label: 'Created', render: (group) => formatDateTime(group.created_at) },
                          {
                              label: '',
                              render: (group) =>
                                  button({
                                      label: 'Open',
                                      onClick: () => ctx.navigate('groups', { id: group.group_id }),
                                  }),
                          },
                      ],
                      rows: filtered,
                      empty: emptyState('No groups match', 'Adjust the filters or create a group.'),
                      rowKey: (group) => group.group_id,
                  })
                : emptyState('No groups found', 'Create a group for an existing account.'),
        );
    };
    renderResults();

    const main = el(
        'div',
        {},
        pageHeader('Groups', {
            subtitle: `${groups.length} groups across ${accounts.length} accounts`,
            actions: accounts.length
                ? [
                      {
                          label: 'Create group',
                          icon: 'plus',
                          variant: 'primary',
                          onClick: () => createDialog(accounts, () => ctx.refresh()),
                      },
                  ]
                : [{ icon: 'refresh', ariaLabel: 'Refresh groups', onClick: () => ctx.refresh() }],
        }),
        toolbar([
            searchField({
                placeholder: 'Search group, account, or name…',
                value: filters.search,
                onInput: (value) => {
                    filters.search = value;
                    renderResults();
                },
            }),
            selectField({
                label: 'Account',
                value: filters.accountId,
                options: [
                    { value: '', label: 'All accounts' },
                    ...accountOptions(accounts),
                ],
                onChange: (value) => {
                    filters.accountId = value;
                    ctx.refresh();
                },
            }),
        ]),
        card(
            'ACL groups',
            accounts.length
                ? results
                : emptyState(
                      'No accounts yet',
                      'Create an agent token first; groups belong to an account.',
                  ),
        ),
    );

    return {
        main,
        detail: route.id ? await groupDetail(route.id, ctx) : null,
    };
}
