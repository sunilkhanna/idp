import { useCallback, useState } from "react";

/** State with undo/redo. `set(next)` pushes a history entry; `reset(v)` clears history. */
export function useHistory(initial) {
  const [s, setS] = useState({ past: [], present: initial, future: [] });
  const set = useCallback(
    (next) =>
      setS((h) => {
        const value = typeof next === "function" ? next(h.present) : next;
        return { past: [...h.past.slice(-99), h.present], present: value, future: [] };
      }),
    []
  );
  const undo = useCallback(
    () => setS((h) => (h.past.length ? { past: h.past.slice(0, -1), present: h.past.at(-1), future: [h.present, ...h.future] } : h)),
    []
  );
  const redo = useCallback(
    () => setS((h) => (h.future.length ? { past: [...h.past, h.present], present: h.future[0], future: h.future.slice(1) } : h)),
    []
  );
  const reset = useCallback((v) => setS({ past: [], present: v, future: [] }), []);
  return { value: s.present, set, undo, redo, reset, canUndo: s.past.length > 0, canRedo: s.future.length > 0 };
}
