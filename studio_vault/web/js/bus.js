/**
 * Lightweight typed Pub/Sub EventBus decoupling Studio Vault UI modules.
 */

const listeners = new Map();

export const Bus = {
  on(topic, handler) {
    if (!listeners.has(topic)) {
      listeners.set(topic, new Set());
    }
    listeners.get(topic).add(handler);
    return () => listeners.get(topic)?.delete(handler);
  },

  off(topic, handler) {
    listeners.get(topic)?.delete(handler);
  },

  emit(topic, payload = {}) {
    const handlers = listeners.get(topic);
    if (!handlers) return;
    for (const fn of Array.from(handlers)) {
      try {
        fn(payload);
      } catch (err) {
        console.error(`[Bus] Error in listener for "${topic}":`, err);
      }
    }
  },
};
