// System: version, backend details and effective configuration.

import { api } from '../api.js';
import {
    badge,
    button,
    card,
    copyText,
    dataTable,
    el,
    errorState,
    kvTable,
    pageHeader,
    statGrid,
} from '../ui.js';

const GROUP_ORDER = ['Network', 'Backend', 'Auth', 'IRC', 'Logging'];
const LOG_LEVELS = ['DEBUG', 'INFO', 'WARNING', 'ERROR'];

function backendRows(backend) {
    const rows = [['Type', backend.type || 'unknown']];
    if (backend.total_messages !== undefined) rows.push(['Messages', String(backend.total_messages)]);
    if (backend.total_channels !== undefined && backend.total_channels !== null) {
        rows.push(['Channels', String(backend.total_channels)]);
    }
    if (backend.type === 'sqlite') {
        rows.push(['Database', backend.db_path || '—']);
        rows.push(['Journal mode', backend.journal_mode || '—']);
        if (backend.db_size_mb !== undefined) rows.push(['Database size', `${backend.db_size_mb} MB`]);
        if (backend.file_size_bytes) rows.push(['File size', `${backend.file_size_mb} MB`]);
        if (backend.wal_size_bytes) rows.push(['WAL size', `${backend.wal_size_mb} MB`]);
        if (backend.freelist_pages !== undefined) rows.push(['Freelist pages', String(backend.freelist_pages)]);
    } else if (backend.type === 'memory' && backend.estimated_size_mb !== undefined) {
        rows.push(['Estimated size', `${backend.estimated_size_mb} MB`]);
    }
    return rows;
}

/** Group fields in the documented order; unknown groups go last. */
export function configGroups(fields) {
    const byGroup = new Map();
    for (const field of fields) {
        const group = field.group || 'Other';
        if (!byGroup.has(group)) byGroup.set(group, []);
        byGroup.get(group).push(field);
    }
    const names = [...byGroup.keys()].sort(
        (left, right) =>
            (GROUP_ORDER.indexOf(left) + 1 || GROUP_ORDER.length + 1) -
                (GROUP_ORDER.indexOf(right) + 1 || GROUP_ORDER.length + 1) ||
            left.localeCompare(right),
    );
    return names.map((name) => [name, byGroup.get(name)]);
}

/** Return an error string for an invalid live value, or null when valid. */
export function validateConfigValue(field, raw) {
    const value = String(raw).trim();
    if (field.key === 'presence_timeout_seconds') {
        if (!/^\d+$/.test(value)) return 'Use a whole number of seconds';
        const number = Number(value);
        if (number < 30 || number > 3600) return 'Must be between 30 and 3600';
        return null;
    }
    if (field.key === 'log_level') {
        if (!LOG_LEVELS.includes(value.toUpperCase())) return `Use one of ${LOG_LEVELS.join(', ')}`;
        return null;
    }
    return null;
}

function sourceVariant(source) {
    if (source === 'cli' || source === 'env') return 'accent';
    if (source === 'settings') return 'warning';
    return '';
}

function fieldBadges(field) {
    const badges = [badge(field.source, sourceVariant(field.source))];
    if (field.secret) badges.push(badge('secret', 'danger'));
    if (field.editable) badges.push(badge('editable'));
    if (field.restart_required) badges.push(badge('restart required', 'warning'));
    return el('div', { className: 'config-badges' }, badges);
}

function hintButton(field) {
    if (!field.cli_hint) return null;
    return button({
        label: 'Copy hint',
        variant: 'ghost',
        ariaLabel: `Copy CLI hint for ${field.label}`,
        onClick: () => {
            copyText(field.cli_hint).catch(() => {});
        },
    });
}

function fieldRow(field, inputs, onBooleanChange) {
    let control;
    if (field.value_type === 'boolean') {
        const checkbox = el('input', {
            type: 'checkbox',
            checked: field.value === 'true',
            disabled: !field.editable,
            'aria-label': field.label,
            dataset: { configKey: field.key },
            on: field.editable
                ? { change: (event) => onBooleanChange(field, event.target.checked) }
                : {},
        });
        if (field.editable) inputs.push({ field, node: checkbox });
        control = checkbox;
    } else if (field.editable && field.key === 'log_level') {
        const select = el(
            'select',
            { className: 'select', 'aria-label': field.label, dataset: { configKey: field.key } },
            LOG_LEVELS.map((level) =>
                el('option', { value: level, selected: level === field.value.toUpperCase() }, level),
            ),
        );
        inputs.push({ field, node: select });
        control = select;
    } else if (field.editable) {
        const input = el('input', {
            className: 'input',
            type: field.value_type === 'number' ? 'number' : 'text',
            min: field.key === 'presence_timeout_seconds' ? '30' : undefined,
            max: field.key === 'presence_timeout_seconds' ? '3600' : undefined,
            value: field.value,
            'aria-label': field.label,
            dataset: { configKey: field.key },
        });
        inputs.push({ field, node: input });
        control = input;
    } else {
        control = el('span', { className: 'config-value mono', text: String(field.value) });
    }
    return el(
        'div',
        { className: 'config-row' },
        el(
            'div',
            { className: 'config-row-main' },
            el('span', { className: 'config-label', text: field.label }),
            fieldBadges(field),
            field.note ? el('span', { className: 'config-note', text: field.note }) : null,
        ),
        el('div', { className: 'config-row-control' }, control, hintButton(field)),
    );
}

function auditTable(audit) {
    return dataTable({
        columns: [
            { label: 'When', render: (row) => row.timestamp },
            { label: 'Who', render: (row) => row.user },
            { label: 'Setting', render: (row) => row.key },
            { label: 'Old', render: (row) => row.old },
            { label: 'New', render: (row) => row.new },
        ],
        rows: audit,
        rowKey: (row, index) => `${row.timestamp}-${index}`,
        empty: el('p', { className: 'muted', text: 'No live setting changes yet.' }),
    });
}

function configCard(config, ctx) {
    const inputs = [];
    const error = el('div', { className: 'config-error', role: 'alert' });

    const commit = async (values) => {
        if (!Object.keys(values).length) return;
        error.textContent = '';
        try {
            await api.updateConfig(values);
            ctx.refresh();
        } catch (failure) {
            error.textContent = failure.message || 'Could not save settings';
        }
    };

    const groups = configGroups(config.fields).map(([name, fields]) =>
        el(
            'section',
            { className: 'config-group' },
            el('h3', { className: 'config-group-title', text: name }),
            fields.map((field) =>
                fieldRow(field, inputs, (changed, checked) =>
                    commit({ [changed.key]: checked }),
                ),
            ),
        ),
    );

    const save = async () => {
        error.textContent = '';
        const values = {};
        for (const { field, node } of inputs) {
            if (field.value_type === 'boolean') continue;
            const message = validateConfigValue(field, node.value);
            if (message) {
                error.textContent = `${field.label}: ${message}`;
                return;
            }
            values[field.key] = field.key === 'presence_timeout_seconds' ? Number(node.value) : node.value.trim().toUpperCase();
        }
        await commit(values);
    };

    const reset = () => {
        error.textContent = '';
        for (const { field, node } of inputs) {
            if (field.value_type === 'boolean') node.checked = field.value === 'true';
            else node.value = field.value;
        }
    };

    return card(
        'Configuration',
        [
            el('p', {
                className: 'config-note',
                text: `Settings file: ${config.settings_file || '<not configured>'}`,
            }),
            ...groups,
            error,
            el(
                'div',
                { className: 'config-actions' },
                button({ label: 'Save', variant: 'primary', onClick: save }),
                button({ label: 'Reset', onClick: reset, disabled: inputs.length === 0 }),
            ),
            el('h3', { className: 'config-group-title', text: 'Change audit' }),
            auditTable(config.audit),
        ],
        {
            actions: [],
        },
    );
}

export async function render(route, ctx) {
    const [systemResult, configResult] = await Promise.allSettled([api.getSystem(), api.getConfig()]);
    const systemCard =
        systemResult.status === 'fulfilled'
            ? card('Backend', kvTable(backendRows(systemResult.value.backend)))
            : errorState(systemResult.reason, () => ctx.refresh());
    const configurationCard =
        configResult.status === 'fulfilled'
            ? configCard(configResult.value, ctx)
            : card('Configuration', errorState(configResult.reason, () => ctx.refresh()));

    const main = el(
        'div',
        {},
        pageHeader('System', { subtitle: 'Process, backend and configuration' }),
        systemResult.status === 'fulfilled'
            ? statGrid([
                  { label: 'Version', value: systemResult.value.version },
                  { label: 'Backend', value: String(systemResult.value.backend.type || 'unknown') },
                  { label: 'Tokens', value: String(systemResult.value.tokens.configured) },
              ])
            : null,
        systemCard,
        configurationCard,
    );
    return { main, detail: null };
}
