// Application shell: sidebar, topbar, router wiring.

import { api } from './api.js';
import { hideLoginOverlay, initAuthForm, logout, showLoginOverlay } from './auth.js';
import { formatCount } from './format.js';
import { navigate, parseHash, startRouter } from './router.js';
import { setConnection, state } from './state.js';
import {
    button,
    el,
    errorState,
    icon,
    loadingState,
    searchField,
    setActiveNav,
    toast,
} from './ui.js';
import * as accounts from './views/accounts.js';
import * as adminUsers from './views/admin_users.js';
import * as channels from './views/channels.js';
import * as groups from './views/groups.js';
import * as messages from './views/messages.js';
import * as overview from './views/overview.js';
import * as prefixes from './views/prefixes.js';
import * as subscriptions from './views/subscriptions.js';
import * as system from './views/system.js';
import * as tokens from './views/tokens.js';
import * as users from './views/users.js';

const VIEWS = {
    overview,
    channels,
    messages,
    subscriptions,
    users,
    'admin-users': adminUsers,
    accounts,
    groups,
    tokens,
    prefixes,
    system,
};

const NAV = [
    {
        title: 'Workspace',
        items: [{ name: 'overview', label: 'Overview', icon: 'dashboard' }],
    },
    {
        title: 'Traffic',
        items: [
            { name: 'channels', label: 'Channels', icon: 'channel', badge: 'channels' },
            { name: 'messages', label: 'Messages', icon: 'message' },
            { name: 'subscriptions', label: 'Subscriptions', icon: 'bell' },
        ],
    },
    {
        title: 'Identity',
        items: [
            { name: 'users', label: 'Agents', icon: 'users' },
            { name: 'admin-users', label: 'Users', icon: 'users' },
            { name: 'accounts', label: 'Accounts', icon: 'users' },
            { name: 'groups', label: 'Groups', icon: 'tag' },
            { name: 'tokens', label: 'Tokens', icon: 'key' },
            { name: 'prefixes', label: 'Prefixes', icon: 'tag' },
        ],
    },
    {
        title: 'System',
        items: [{ name: 'system', label: 'System', icon: 'system' }],
    },
];

const TITLES = {
    overview: 'Overview',
    channels: 'Channels',
    messages: 'Messages',
    subscriptions: 'Subscriptions',
    users: 'Agents',
    'admin-users': 'Users',
    accounts: 'Accounts',
    groups: 'Groups',
    tokens: 'Tokens',
    prefixes: 'Prefixes',
    system: 'System',
};

const THEME_BUTTONS = ['light', 'auto', 'dark'];
let currentCleanup = null;
let routerStarted = false;
let connectionPill = null;

function connectionLabel() {
    if (!connectionPill) return;
    connectionPill.className = `status-pill status-${state.connection === 'online' ? 'online' : state.connection === 'offline' ? 'offline' : 'muted'}`;
    connectionPill.replaceChildren(
        el('span', { className: 'status-dot' }),
        el('span', { className: 'connection-label', text: state.connection }),
    );
}

function updateConnection(value) {
    setConnection(value);
    connectionLabel();
}

function brandStrip() {
    return el(
        'div',
        { className: 'sb-brand' },
        el(
            'a',
            { href: '#/overview', 'aria-label': 'Mansio admin home' },
            el('span', { className: 'brand-mark', 'aria-hidden': 'true' }, icon('message', 15)),
            el('span', {}, el('span', { text: 'Mansio' }), el('span', { className: 'brand-sub', text: 'Admin console' })),
        ),
    );
}

function renderSidebar() {
    const sidebar = document.getElementById('sidebar');
    if (!sidebar) return;
    sidebar.replaceChildren(
        brandStrip(),
        ...NAV.map((section) =>
            el(
                'div',
                { className: 'nav-section' },
                el('div', { className: 'nav-section-title', text: section.title }),
                el(
                    'ul',
                    { className: 'nav-list' },
                    section.items.map((item) =>
                        el(
                            'li',
                            {},
                            el(
                                'a',
                                {
                                    className: 'nav-link',
                                    href: `#/${item.name}`,
                                    dataset: { nav: item.name },
                                },
                                icon(item.icon, 15),
                                el('span', { className: 'nav-label', text: item.label }),
                                item.badge === 'channels' && state.channels.length
                                    ? el('span', { className: 'nav-badge', text: formatCount(state.channels.length) })
                                    : null,
                            ),
                        ),
                    ),
                ),
            ),
        ),
        el('div', { className: 'sidebar-footer', text: 'Mansio admin console' }),
    );
    setActiveNav(state.route && state.route.name);
}

function wireTheme() {
    const switcher = document.getElementById('themeSwitcher');
    if (!switcher) return;
    switcher.addEventListener('click', (event) => {
        const target = /** @type {Element} */ (event.target);
        const button = /** @type {HTMLElement|null} */ (target.closest('button[data-theme]'));
        if (!button) return;
        setTheme(button.dataset.theme);
    });
}

function updateThemeSwitcher() {
    const current = localStorage.getItem('mansio-theme') || 'auto';
    document.querySelectorAll('#themeSwitcher button').forEach((buttonNode) => {
        const button = /** @type {HTMLElement} */ (buttonNode);
        button.classList.toggle('active', button.dataset.theme === current);
    });
}

function applyMode(theme) {
    const dark = theme === 'auto'
        ? window.matchMedia('(prefers-color-scheme: dark)').matches
        : theme === 'dark';
    document.documentElement.dataset.mode = dark ? 'dark' : 'light';
}

function setTheme(theme) {
    if (THEME_BUTTONS.includes(theme)) localStorage.setItem('mansio-theme', theme);
    else localStorage.removeItem('mansio-theme');
    if (theme === 'dark' || theme === 'light') {
        document.documentElement.dataset.theme = theme;
    } else {
        document.documentElement.removeAttribute('data-theme');
    }
    applyMode(theme);
    updateThemeSwitcher();
    if (state.route && state.route.name === 'overview') refresh();
}

function renderTopbarBrand() {
    const topbar = document.querySelector('.topbar');
    if (!topbar) return;
    const existing = topbar.querySelector('.brand');
    if (existing) {
        existing.classList.add('topbar-brand');
        return;
    }
    topbar.prepend(
        el(
            'a',
            { className: 'brand topbar-brand', href: '#/overview', 'aria-label': 'Mansio admin home' },
            el('span', { className: 'brand-mark', 'aria-hidden': 'true' }, icon('message', 15)),
            el('span', { className: 'brand-name', text: 'Mansio' }),
        ),
    );
}

function renderTopbar() {
    const actions = document.getElementById('topbarActions');
    if (!actions) return;
    connectionPill = el('span', { className: 'status-pill status-muted' });
    connectionLabel();
    const logoutButton = button({
        label: 'Log out',
        ariaLabel: 'Log out',
        onClick: () => logout(() => showLoginOverlay()),
    });
    logoutButton.id = 'logoutButton';
    logoutButton.classList.toggle('hidden', !state.auth.required);
    actions.replaceChildren(
        connectionPill,
        button({ icon: 'refresh', ariaLabel: 'Refresh', onClick: () => refresh() }),
        button({
            icon: 'settings',
            ariaLabel: 'Settings',
            onClick: () => {
                const popup = document.getElementById('settingsPopup');
                if (popup) popup.classList.toggle('hidden');
                updateThemeSwitcher();
            },
        }),
        logoutButton,
    );
}

function wireGlobalSearch() {
    const host = document.getElementById('globalSearch');
    if (!host) return;
    const field = searchField({
        placeholder: 'Jump to channel…',
        onInput: () => {},
    });
    const input = field.querySelector('input');
    input.addEventListener('keydown', (event) => {
        if (event.key !== 'Enter') return;
        const query = input.value.trim().toLowerCase();
        if (!query) return;
        const match = state.channels.find((channel) => channel.name.toLowerCase().includes(query));
        if (match) {
            input.value = '';
            navigate('channels', { id: match.name });
        } else {
            toast('No channel matches that search', 'error');
        }
    });
    host.replaceChildren(field);
}

function refresh() {
    renderRoute(state.route || parseHash());
}

let detailCloseTimer = null;

function clearDetailCloseTimer() {
    if (detailCloseTimer === null) return;
    window.clearTimeout(detailCloseTimer);
    detailCloseTimer = null;
}

function showDetail(node) {
    clearDetailCloseTimer();
    const detailSlot = document.getElementById('detailPane');
    const shell = document.getElementById('appShell');
    if (!detailSlot || !shell) return;
    detailSlot.replaceChildren(node);
    void detailSlot.offsetWidth;
    shell.classList.add('has-detail');
}

function hideDetail(immediate = false) {
    clearDetailCloseTimer();
    const detailSlot = document.getElementById('detailPane');
    const shell = document.getElementById('appShell');
    if (!detailSlot || !shell) return;
    if (immediate || !shell.classList.contains('has-detail')) {
        shell.classList.remove('has-detail');
        detailSlot.replaceChildren();
        return;
    }
    shell.classList.remove('has-detail');
    detailCloseTimer = window.setTimeout(() => {
        detailCloseTimer = null;
        if (!shell.classList.contains('has-detail')) detailSlot.replaceChildren();
    }, 200);
}

function updateChrome(route) {
    state.route = route;
    setActiveNav(route.name);
    const title = TITLES[route.name] || TITLES.overview;
    const breadcrumb = document.getElementById('breadcrumb');
    if (breadcrumb) breadcrumb.textContent = route.id ? `${title} / ${route.id}` : title;
    document.title = `${route.id || title} · Mansio Admin`;
}

function routeKey(route) {
    return `${route.name}|${route.query ? route.query.toString() : ''}`;
}

async function renderRoute(route) {
    const previousRoute = state.route;
    const sameView = Boolean(previousRoute) && routeKey(previousRoute) === routeKey(route);
    updateChrome(route);
    if (state.auth.required && !state.auth.authenticated) {
        showLoginOverlay();
        hideDetail(true);
        return;
    }
    const main = document.getElementById('mainPane');
    if (!main) return;

    if (currentCleanup) {
        currentCleanup();
        currentCleanup = null;
    }
    if (!sameView || !main.hasChildNodes()) main.replaceChildren(loadingState('Loading…'));
    if (!route.id) hideDetail();

    const view = VIEWS[route.name] || VIEWS.overview;
    const ctx = {
        navigate: (name, options) => navigate(name, options),
        refresh: () => refresh(),
    };
    try {
        const result = await view.render({ ...route }, ctx);
        if (state.route !== route) return;
        const scrollTop = main.scrollTop;
        main.replaceChildren(result.main || errorState('Empty view'));
        if (sameView) main.scrollTop = scrollTop;
        if (result.detail) showDetail(result.detail);
        else hideDetail();
        currentCleanup = result.cleanup || null;
        updateConnection('online');
    } catch (error) {
        if (sameView && main.hasChildNodes()) {
            toast(error.message || 'Failed to load the view', 'error');
        } else {
            main.replaceChildren(errorState(error, () => refresh()));
        }
        hideDetail();
        updateConnection('offline');
    }
    renderSidebar();
}

function closeDetail() {
    const route = state.route;
    if (!route || !route.id) return;
    const options = {};
    if (route.query && [...route.query.keys()].length) options.query = route.query;
    navigate(route.name, options);
}

function wireOutsideDetailClick() {
    document.addEventListener('click', (event) => {
        const shell = document.getElementById('appShell');
        const detail = document.getElementById('detailPane');
        if (!shell || !detail || !shell.classList.contains('has-detail')) return;
        const target = /** @type {Element} */ (event.target);
        if (detail.contains(target)) return;
        if (target.closest('button, a, input, select, textarea, label, summary, [role="row"], tr, .list-row, .message')) {
            return;
        }
        closeDetail();
    });
}

function start() {
    if (!routerStarted) {
        routerStarted = true;
        startRouter(renderRoute);
    } else {
        refresh();
    }
}

async function init() {
    renderTopbarBrand();
    renderSidebar();
    renderTopbar();
    wireTheme();
    wireGlobalSearch();
    wireOutsideDetailClick();
    updateThemeSwitcher();
    api.onUnauthorized = () => {
        state.auth.authenticated = false;
        showLoginOverlay();
    };
    api.onConnection = (online) => updateConnection(online ? 'online' : 'offline');
    initAuthForm(() => {
        document.body.classList.remove('auth-pending');
        hideLoginOverlay();
        start();
    });

    try {
        const auth = await api.checkAuth();
        state.auth = {
            required: Boolean(auth.required),
            authenticated: auth.authenticated !== false,
        };
    } catch {
        state.auth = { required: false, authenticated: true };
    }
    renderTopbar();
    if (state.auth.required && !state.auth.authenticated) {
        showLoginOverlay();
        return;
    }
    document.body.classList.remove('auth-pending');
    start();
}

init();
