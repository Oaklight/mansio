// Pure formatting helpers. No DOM access beyond what is passed in.

export const SENDER_TONE_COUNT = 12;

/**
 * Hash a sender name into a palette slot.
 * @param {string|null|undefined} sender
 * @returns {number} Zero-based slot.
 */
function toneSlot(sender) {
    const value = String(sender || '');
    let hash = 2166136261;
    for (let index = 0; index < value.length; index += 1) {
        hash ^= value.charCodeAt(index);
        hash = Math.imul(hash, 16777619);
    }
    return (hash >>> 0) % SENDER_TONE_COUNT;
}

/**
 * Map a sender to a stable palette slot.
 *
 * The mapping is hash-based, so a sender keeps the same colour across page
 * loads and independent of the order in which messages were first seen.
 *
 * @param {string|null|undefined} sender
 * @returns {number} Palette slot from 1 to SENDER_TONE_COUNT.
 */
export function senderTone(sender) {
    return toneSlot(sender) + 1;
}

/**
 * Assign distinct palette slots to the senders visible in a view.
 *
 * Names are sorted before assignment, so the mapping does not depend on the
 * order in which senders were seen. A hash collision takes the next free slot.
 *
 * @param {Iterable<string|null|undefined>} senders
 * @returns {Object<string, number>} Sender name to palette slot.
 */
export function senderTones(senders) {
    const names = [...new Set([...senders].map((sender) => String(sender || 'unknown')))].sort();
    const used = new Set();
    /** @type {Object<string, number>} */
    const tones = {};
    for (const name of names) {
        let slot = toneSlot(name);
        for (let attempt = 0; attempt < SENDER_TONE_COUNT && used.has(slot); attempt += 1) {
            slot = (slot + 1) % SENDER_TONE_COUNT;
        }
        used.add(slot);
        tones[name] = slot + 1;
    }
    return tones;
}

export function formatTime(iso) {
    if (!iso) return '—';
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return iso;
    return date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
}

export function formatDateTime(iso) {
    if (!iso) return '—';
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return iso;
    return date.toLocaleString();
}

export function formatUptime(seconds) {
    if (seconds === undefined || seconds === null) return '—';
    const days = Math.floor(seconds / 86400);
    const hours = Math.floor((seconds % 86400) / 3600);
    const minutes = Math.floor((seconds % 3600) / 60);
    if (days > 0) return `${days}d ${hours}h ${minutes}m`;
    if (hours > 0) return `${hours}h ${minutes}m`;
    return `${minutes}m`;
}

export function formatCount(value) {
    return typeof value === 'number' ? value.toLocaleString() : '—';
}

export function shortId(id) {
    return typeof id === 'string' && id.length > 8 ? `${id.slice(0, 8)}…` : String(id);
}
