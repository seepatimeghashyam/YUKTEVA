import { useCallback, useEffect, useRef, useState } from 'react';
import { backend, type ModelsState, type RuntimeSettings } from './backend';
import { toErrorMessage } from './format';

export type RuntimeSettingsBusy = 'model' | 'unload' | 'settings' | null;

export interface RuntimeSettingsController {
  models: ModelsState | null;
  settings: RuntimeSettings | null;
  loading: boolean;
  busy: RuntimeSettingsBusy;
  error: string | null;
  message: string | null;
  refresh: () => Promise<void>;
  selectModel: (model: string) => Promise<void>;
  unloadModel: () => Promise<void>;
  updateSettings: (update: { tools?: boolean; think?: boolean }) => Promise<void>;
  clearMessage: () => void;
}

export function useRuntimeSettings(enabled: boolean, refreshKey: string): RuntimeSettingsController {
  const [models, setModels] = useState<ModelsState | null>(null);
  const [settings, setSettings] = useState<RuntimeSettings | null>(null);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState<RuntimeSettingsBusy>(null);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const requestRef = useRef(0);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const refresh = useCallback(async () => {
    const request = requestRef.current + 1;
    requestRef.current = request;
    setLoading(true);
    const [modelsResult, settingsResult] = await Promise.allSettled([
      backend.listModels(),
      backend.getSettings(),
    ]);
    if (!mountedRef.current || requestRef.current !== request) return;
    const errors: string[] = [];
    if (modelsResult.status === 'fulfilled') {
      setModels(modelsResult.value);
    } else {
      errors.push(toErrorMessage(modelsResult.reason));
    }
    if (settingsResult.status === 'fulfilled') {
      setSettings(settingsResult.value);
    } else {
      errors.push(toErrorMessage(settingsResult.reason));
    }
    setError(errors.length > 0 ? errors.join(' ') : null);
    setLoading(false);
  }, []);

  useEffect(() => {
    if (!enabled) return;
    void refresh();
  }, [enabled, refresh, refreshKey]);

  const selectModel = useCallback(
    async (model: string) => {
      if (busy) return;
      setBusy('model');
      setError(null);
      setMessage(null);
      try {
        const result = await backend.setModel(model);
        if (!mountedRef.current) return;
        setMessage(`Active model set to ${result.model}.`);
        await refresh();
      } catch (cause) {
        if (mountedRef.current) setError(toErrorMessage(cause));
      } finally {
        if (mountedRef.current) setBusy(null);
      }
    },
    [busy, refresh],
  );

  const unloadModel = useCallback(async () => {
    if (busy) return;
    setBusy('unload');
    setError(null);
    setMessage(null);
    try {
      const result = await backend.unloadModel();
      if (!mountedRef.current) return;
      setMessage(
        result.message ||
          (result.pending ? 'The model will unload when the current turn finishes.' : 'Model unloaded.'),
      );
    } catch (cause) {
      if (mountedRef.current) setError(toErrorMessage(cause));
    } finally {
      if (mountedRef.current) setBusy(null);
    }
  }, [busy]);

  const updateSettings = useCallback(
    async (update: { tools?: boolean; think?: boolean }) => {
      if (busy) return;
      setBusy('settings');
      setError(null);
      setMessage(null);
      try {
        const next = await backend.updateSettings(update);
        if (!mountedRef.current) return;
        setSettings(next);
      } catch (cause) {
        if (mountedRef.current) setError(toErrorMessage(cause));
      } finally {
        if (mountedRef.current) setBusy(null);
      }
    },
    [busy],
  );

  const clearMessage = useCallback(() => setMessage(null), []);

  return {
    models,
    settings,
    loading,
    busy,
    error,
    message,
    refresh,
    selectModel,
    unloadModel,
    updateSettings,
    clearMessage,
  };
}
