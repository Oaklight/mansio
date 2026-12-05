// Minimal DOM stand-in for view renderer tests.

export class FakeNode {
    constructor(tagName) {
        this.tagName = tagName;
        this.children = [];
        this.attributes = {};
        this.dataset = {};
        this.listeners = {};
        this.className = '';
        this.textContent = '';
        this.value = '';
        this.checked = false;
        this.disabled = false;
        this.selected = false;
        this.id = '';
        this.classList = {
            add: (name) => {
                const set = new Set(this.className.split(/\s+/).filter(Boolean));
                set.add(name);
                this.className = [...set].join(' ');
            },
            remove: (name) => {
                const set = new Set(this.className.split(/\s+/).filter(Boolean));
                set.delete(name);
                this.className = [...set].join(' ');
            },
            toggle: (name, force) => {
                const set = new Set(this.className.split(/\s+/).filter(Boolean));
                const on = force === undefined ? !set.has(name) : Boolean(force);
                if (on) set.add(name);
                else set.delete(name);
                this.className = [...set].join(' ');
            },
            contains: (name) => this.className.split(/\s+/).includes(name),
        };
    }

    appendChild(child) {
        this.children.push(child);
        child.parentNode = this;
        return child;
    }

    replaceChildren(...children) {
        this.children = [];
        for (const child of children) this.appendChild(child);
    }

    setAttribute(name, value) {
        this.attributes[name] = String(value);
    }

    getAttribute(name) {
        return this.attributes[name];
    }

    removeAttribute(name) {
        delete this.attributes[name];
    }

    addEventListener(event, handler) {
        (this.listeners[event] ||= []).push(handler);
    }

    removeEventListener(event, handler) {
        this.listeners[event] = (this.listeners[event] || []).filter((item) => item !== handler);
    }

    querySelector(selector) {
        return find(this, selector, true);
    }

    querySelectorAll(selector) {
        const matches = [];
        walk(this, (node) => {
            if (node !== this && matchesSelector(node, selector)) matches.push(node);
        });
        return matches;
    }

    focus() {
        if (globalThis.document) globalThis.document.activeElement = this;
    }

    remove() {
        if (!this.parentNode) return;
        this.parentNode.children = this.parentNode.children.filter((child) => child !== this);
        this.parentNode = null;
    }
}

function walk(node, visit) {
    visit(node);
    for (const child of node.children || []) walk(child, visit);
}

function matchesSelector(node, selector) {
    if (selector.startsWith('#')) return node.id === selector.slice(1);
    if (selector.startsWith('.')) return node.className.split(/\s+/).includes(selector.slice(1));
    if (selector.startsWith('[')) {
        const name = selector.slice(1, -1).split('=')[0];
        return Object.prototype.hasOwnProperty.call(node.attributes, name);
    }
    return node.tagName === selector;
}

function find(node, selector, excludeSelf = false) {
    let result = null;
    walk(node, (candidate) => {
        if (result || (excludeSelf && candidate === node)) return;
        if (matchesSelector(candidate, selector)) result = candidate;
    });
    return result;
}

export function installDom() {
    const ids = {};
    const body = new FakeNode('body');
    const document = {
        activeElement: null,
        body,
        createElement: (tagName) => new FakeNode(tagName),
        createElementNS: (_namespace, tagName) => new FakeNode(tagName),
        createTextNode: (text) => {
            const node = new FakeNode('#text');
            node.textContent = text;
            return node;
        },
        getElementById: (id) => ids[id] || null,
        querySelector: () => null,
        querySelectorAll: () => [],
        addEventListener: () => {},
        removeEventListener: () => {},
    };
    ids.toastContainer = new FakeNode('div');
    ids.toastContainer.id = 'toastContainer';
    const previous = {
        document: globalThis.document,
        Node: globalThis.Node,
        window: globalThis.window,
    };
    globalThis.document = document;
    globalThis.Node = FakeNode;
    globalThis.window = {
        location: { origin: 'http://localhost:8741', hash: '' },
        history: { replaceState: () => {} },
        setTimeout: (fn) => {
            if (typeof fn === 'function') fn();
            return 0;
        },
        clearTimeout: () => {},
        addEventListener: () => {},
        dispatchEvent: () => {},
    };
    return {
        document,
        toastContainer: ids.toastContainer,
        cleanup() {
            globalThis.document = previous.document;
            globalThis.Node = previous.Node;
            globalThis.window = previous.window;
        },
    };
}

export function textOf(node) {
    if (!node) return '';
    if (node.tagName === '#text') return node.textContent;
    return [node.textContent || '', ...node.children.map(textOf)].join(' ');
}

export function byClass(root, className) {
    return root.querySelectorAll(`.${className}`);
}

export function buttonByText(root, label) {
    return root.querySelectorAll('button').find((node) => textOf(node).includes(label)) || null;
}
