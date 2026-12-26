import { useRef, useState } from 'react';
import { createCommandIdempotencyKey } from '../services/droneApiService';
import { fetchGcsResource } from '../services/gcsApiService';
import { submitCommandWithLifecycleFeedback, trackCommandReceipt } from '../utilities/commandLifecycleFeedback';

/** Native Return uses the normal command journal; uncertain writes are lookup-only. */
export default function useNativeReturnRecovery(storageKey, callbacks = {}) {
  const key = storageKey ? `${storageKey}:native-rtl` : null;
  const [pending, setPending] = useState(() => {
    try {
      const saved = key && JSON.parse(sessionStorage.getItem(key));
      return saved?.mission_type === 104 && saved.idempotency_key && Array.isArray(saved.target_drone_ids)
        && saved.target_drone_ids.length && saved.target_drone_ids.every(id => typeof id === 'string' && /^[1-9]\d*$/.test(id))
        && new Set(saved.target_drone_ids).size === saved.target_drone_ids.length ? saved : null;
    } catch (_) { return null; }
  });
  const pendingRef = useRef(pending);
  const lock = useRef(false);
  const [busy, setBusy] = useState('');
  const [status, setStatus] = useState('');
  const remember = command => {
    if (command) sessionStorage.setItem(key, JSON.stringify(command));
    else sessionStorage.removeItem(key);
    pendingRef.current = command;
    setPending(command);
  };
  const run = async targets => {
    if (!key || lock.current || (targets && pendingRef.current)) return;
    const command = pendingRef.current || { mission_type: 104, trigger_time: 0,
      target_drone_ids: [...targets], idempotency_key: createCommandIdempotencyKey(),
      uiMeta: { operatorLabel: 'PX4 Return' } };
    lock.current = true;
    setBusy(pendingRef.current ? 'Checking receipt…' : 'Sending Return…');
    setStatus('');
    let posted = false;
    try {
      if (pendingRef.current) {
        const { data } = await fetchGcsResource('/api/v1/commands/lookup', {
          params: { idempotency_key: command.idempotency_key }, timeout: 5000,
        });
        trackCommandReceipt(command, data, callbacks);
      } else {
        remember(command); // Persist the exact targets and identity before the write.
        posted = true;
        await submitCommandWithLifecycleFeedback(command, { ...callbacks,
          onReceiptChecking: () => setBusy('Checking receipt…') });
      }
      remember(null);
      setStatus(`PX4 Return requested · ${command.target_drone_ids.map(id => `H${id}`).join(', ')}`);
    } catch (error) {
      const status = error?.response?.status;
      const rejected = error?.response?.data?.detail?.dispatched === false
        || (status >= 400 && status < 500 && status !== 408);
      if (posted && rejected) remember(null);
      const detail = error?.response?.data?.detail;
      setStatus(pendingRef.current ? 'PX4 Return unconfirmed. Check receipt.'
        : typeof detail === 'string' ? detail : 'PX4 Return not sent. Review again.');
    } finally { lock.current = false; setBusy(''); }
  };
  return { pending, busy, status, send: targets => run(targets), check: () => pendingRef.current && run() };
}
