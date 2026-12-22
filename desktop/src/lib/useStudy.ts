import { useCallback, useEffect, useRef, useState } from 'react';
import {
  backend,
  type StudyAction,
  type StudyActionResult,
  type StudyState,
} from './backend';
import { toErrorMessage } from './format';

export interface StudyNotice {
  ok: boolean;
  text: string;
}

export interface StudyController {
  open: boolean;
  setOpen: (open: boolean) => void;
  state: StudyState | null;
  loading: boolean;
  busy: boolean;
  error: string | null;
  notice: StudyNotice | null;
  refresh: () => Promise<void>;
  run: (action: StudyAction, payload?: Record<string, unknown>) => Promise<StudyActionResult | null>;
  clearNotice: () => void;
}

export function useStudy(enabled: boolean): StudyController {
  const [open, setOpen] = useState(false);
  const [state, setState] = useState<StudyState | null>(null);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<StudyNotice | null>(null);
  const requestRef = useRef(0);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const refresh = useCallback(async () => {
    if (!enabled) return;
    const request = requestRef.current + 1;
    requestRef.current = request;
    setLoading(true);
    try {
      const next = await backend.studyState();
      if (!mountedRef.current || requestRef.current !== request) return;
      setState(next);
      setError(null);
    } catch (cause) {
      if (!mountedRef.current || requestRef.current !== request) return;
      setError(toErrorMessage(cause));
    } finally {
      if (mountedRef.current && requestRef.current === request) setLoading(false);
    }
  }, [enabled]);

  useEffect(() => {
    if (!open) return;
    if (!enabled) {
      setError('The local runtime is not connected.');
      return;
    }
    void refresh();
  }, [open, enabled, refresh]);

  // Keep the due-count badge honest without polling: one lightweight fetch
  // when the runtime becomes ready, then refresh after each study action.
  useEffect(() => {
    if (!enabled) return;
    void refresh();
  }, [enabled, refresh]);

  const run = useCallback(
    async (action: StudyAction, payload?: Record<string, unknown>) => {
      if (busy) return null;
      setBusy(true);
      setError(null);
      setNotice(null);
      try {
        const result = await backend.studyAction(action, payload ?? {});
        if (!mountedRef.current) return result;
        if (result.message || result.status) {
          setNotice({ ok: result.ok, text: result.message || result.status });
        }
        if (action === 'off') {
          setState((previous) =>
            previous
              ? { ...previous, active: null, status: result.status || previous.status }
              : previous,
          );
        } else {
          await refresh();
        }
        return result;
      } catch (cause) {
        if (mountedRef.current) setError(toErrorMessage(cause));
        return null;
      } finally {
        if (mountedRef.current) setBusy(false);
      }
    },
    [busy, refresh],
  );

  const clearNotice = useCallback(() => setNotice(null), []);

  return {
    open,
    setOpen,
    state,
    loading,
    busy,
    error,
    notice,
    refresh,
    run,
    clearNotice,
  };
}
