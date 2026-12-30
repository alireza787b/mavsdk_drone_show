import React, { useEffect, useRef, useState } from 'react';
import { useLocation } from 'react-router-dom';
import { FaMap, FaRedoAlt, FaSave } from 'react-icons/fa';
import { DocsLink } from '../ui';
import { ActionButton } from '../ui/ActionButton';
import {
  applyDashboardMapSettings,
  checkMapboxConnection,
  checkMapTilerConnection,
  fetchDashboardMapSettings,
  isPublicMapboxToken,
  isPublicMapTilerKey,
  MAP_PROVIDER_LABELS,
  MAPBOX_STYLES,
  MAPTILER_STYLES,
  readMapSettings,
  TILE_LAYERS,
} from '../../config/mapConfig';
import { useMapContext } from '../../contexts/MapContext';
import { fetchGcsResource, GCS_ROUTE_KEYS, putGcsResource } from '../../services/gcsApiService';

const REQUEST_TIMEOUT_MS = 8000;
const mapFields = ['provider', 'default_layer', 'mapbox_style', 'maptiler_style'];
const services = {
  mapbox: {
    label: 'Mapbox', field: 'mapbox_token', configured: 'token_configured', key: 'mapboxToken',
    styleField: 'mapbox_style', styles: MAPBOX_STYLES, styleKey: 'mapboxStyle', check: checkMapboxConnection,
    validate: isPublicMapboxToken, maxLength: 2048, placeholder: 'pk.…', keyLabel: 'Public Mapbox token',
    keyHint: 'Enter a public Mapbox token starting with pk.', keysUrl: 'https://account.mapbox.com/access-tokens/',
  },
  maptiler: {
    label: 'MapTiler', field: 'maptiler_key', configured: 'maptiler_key_configured', key: 'maptilerToken',
    styleField: 'maptiler_style', styles: MAPTILER_STYLES, styleKey: 'maptilerStyle', check: checkMapTilerConnection,
    validate: isPublicMapTilerKey, maxLength: 128, placeholder: 'API key', keyLabel: 'Public MapTiler API key',
    keyHint: 'Enter a MapTiler API key from the API keys page.', keysUrl: 'https://cloud.maptiler.com/account/keys/',
  },
};

const mapServices = Object.values(services);

function matchesSnapshot(snapshot, expected) {
  return mapFields.every(field => snapshot[field] === expected[field]) &&
    mapServices.every(service => expected[service.field] === undefined || snapshot[service.configured] === Boolean(expected[service.field]));
}

function matchesPublicSettings(settings, snapshot, expected) {
  return settings.providerPreference === snapshot.provider && settings.defaultLayer === snapshot.default_layer &&
    mapServices.every(service => settings[service.styleKey] === snapshot[service.styleField] &&
      Boolean(settings[service.key]) === snapshot[service.configured] &&
      (expected[service.field] === undefined || settings[service.key] === expected[service.field]));
}

export default function StationMapSettings({ isAdmin, authEnabled }) {
  const { hash } = useLocation();
  const section = useRef(null);
  const adminMaps = useMapContext();
  const [snapshot, setSnapshot] = useState(null);
  const [draft, setDraft] = useState(null);
  const [keyProvider, setKeyProvider] = useState('maptiler');
  const [draftKeys, setDraftKeys] = useState({});
  const [operation, setOperation] = useState('');
  const [notice, setNotice] = useState(null);
  const [test, setTest] = useState(null);
  const [expectedSave, setExpectedSave] = useState(null);

  const resetDraft = (current) => {
    setSnapshot(current);
    setDraft(current);
    setKeyProvider(services[current.provider] ? current.provider : current.token_configured && !current.maptiler_key_configured ? 'mapbox' : 'maptiler');
    setDraftKeys({});
    setTest(null);
  };

  useEffect(() => {
    if (hash === '#maps') section.current?.scrollIntoView?.({ block: 'start' });
  }, [hash]);

  useEffect(() => {
    if (!isAdmin) return undefined;
    const controller = new AbortController();
    setOperation('loading');
    fetchGcsResource(GCS_ROUTE_KEYS.mapSettings, { signal: controller.signal, timeout: REQUEST_TIMEOUT_MS })
      .then(({ data }) => { if (!controller.signal.aborted) resetDraft(data); })
      .catch(error => {
        if (!controller.signal.aborted) setNotice({ error: true, text: error?.response?.status === 404
          ? 'Station map settings require a managed dashboard installation.' : 'Station map settings are unavailable.' });
      })
      .finally(() => { if (!controller.signal.aborted) setOperation(''); });
    return () => controller.abort();
  }, [isAdmin]);

  const changeField = (field, value) => {
    setDraft(current => ({ ...current, [field]: value }));
    setNotice(null);
    if (field === 'provider' && services[value]) setKeyProvider(value);
    setTest(null);
  };

  const service = services[keyProvider];
  const candidateKey = draftKeys[service.field]?.trim() || '';
  const removeKey = draftKeys[service.field] === null;
  const changedKeys = {};
  for (const { field } of mapServices) {
    const candidate = draftKeys[field]?.trim();
    if (candidate || draftKeys[field] === null) changedKeys[field] = candidate || '';
  }
  const invalidService = mapServices.find(item => changedKeys[item.field] && !item.validate(changedKeys[item.field]));
  const invalidKey = Boolean(candidateKey) && !service.validate(candidateKey);
  const dirty = snapshot && (mapFields.some(field => draft[field] !== snapshot[field]) || Object.keys(changedKeys).length > 0);
  const blocked = Boolean(operation || expectedSave || !snapshot?.writable);

  async function loadSettings() {
    setOperation('loading');
    setNotice(null);
    try {
      const { data } = await fetchGcsResource(GCS_ROUTE_KEYS.mapSettings, { timeout: REQUEST_TIMEOUT_MS });
      resetDraft(data);
    } catch (error) {
      setNotice({ error: true, text: error?.response?.status === 404
        ? 'Station map settings require a managed dashboard installation.' : 'Station map settings are unavailable.' });
    } finally {
      setOperation('');
    }
  }

  async function verifySettings(expected) {
    setOperation('checking');
    setNotice(null);
    try {
      const [current, served] = await Promise.all([
        fetchGcsResource(GCS_ROUTE_KEYS.mapSettings, { timeout: REQUEST_TIMEOUT_MS }),
        fetchDashboardMapSettings(),
      ]);
      const fresh = current.data;
      const effective = readMapSettings(served);
      if (!matchesPublicSettings(effective, fresh, {})) {
        setNotice({ error: true, text: 'The dashboard has not confirmed the saved settings. Check again.' });
        return;
      }
      applyDashboardMapSettings(served);
      resetDraft(fresh);
      setExpectedSave(null);
      const verified = matchesSnapshot(fresh, expected) && matchesPublicSettings(effective, fresh, expected);
      setNotice({ error: !verified, text: verified ? 'Map settings saved and verified.' : 'The station has different settings. Review the current values.' });
    } catch {
      setNotice({ error: true, text: 'Map settings could not be verified. Check again.' });
    } finally {
      setOperation('');
    }
  }

  async function save(event) {
    event.preventDefault();
    if (blocked || !dirty || invalidService) return;
    const expected = {
      revision: snapshot.revision,
      ...Object.fromEntries(mapFields.map(field => [field, draft[field]])),
      ...changedKeys,
    };
    setOperation('saving');
    setNotice(null);
    try {
      await putGcsResource(GCS_ROUTE_KEYS.mapSettings, expected, { timeout: REQUEST_TIMEOUT_MS });
    } catch (error) {
      const status = error?.response?.status;
      if (status && status < 500) {
        setNotice({ error: true, text: status === 409
          ? 'The station could not apply this edit. Reload the settings and review them.'
          : 'The station rejected the map settings. Check the fields and your sign-in.' });
        setSnapshot(current => status === 409 ? { ...current, writable: false } : current);
        setOperation('');
        return;
      }
    }
    setExpectedSave(expected);
    await verifySettings(expected);
  }

  async function testConnection() {
    setOperation('testing');
    setTest(null);
    try {
      const key = candidateKey || readMapSettings(await fetchDashboardMapSettings())[service.key];
      const result = await service.check(key, draft[service.styleField]);
      setTest({ error: !result.available, text: result.available ? `${service.label} is reachable from this browser.` : result.reason });
    } catch {
      setTest({ error: true, text: `The browser could not check the saved ${service.label} key.` });
    } finally {
      setOperation('');
    }
  }

  function changeKey(value) {
    setDraftKeys(current => ({ ...current, [service.field]: value }));
    setTest(null);
    setNotice(null);
  }

  return (
    <article id="maps" ref={section} className="runtime-admin-page__card runtime-admin-page__card--wide station-map-settings" aria-labelledby="station-maps-title">
      <div className="runtime-admin-page__card-header">
        <FaMap aria-hidden="true" />
        <h2 id="station-maps-title">Maps</h2>
        <DocsLink route="/globe-view" />
      </div>
      {!isAdmin ? (
        <p className="runtime-admin-page__empty">{authEnabled ? 'An administrator can change the station defaults.' : 'Enable station sign-in to edit the map defaults here.'}</p>
      ) : draft ? (
        <form className="station-map-settings__form" onSubmit={save}>
          <div className="station-map-settings__fields">
            <label>Default provider
              <select value={draft.provider} disabled={blocked} onChange={event => changeField('provider', event.target.value)}>
                {Object.entries(MAP_PROVIDER_LABELS).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
              </select>
            </label>
            <label>Free map layer
              <select value={draft.default_layer} disabled={blocked} onChange={event => changeField('default_layer', event.target.value)}>
                {Object.entries(TILE_LAYERS).map(([key, layer]) => <option key={key} value={key}>{layer.name}</option>)}
              </select>
            </label>
            <label>{service.label} style
              <select value={draft[service.styleField]} disabled={blocked} onChange={event => changeField(service.styleField, event.target.value)}>
                {Object.entries(service.styles).map(([key, name]) => <option key={key} value={key}>{name}</option>)}
              </select>
            </label>
            <label>{service.keyLabel}
              <input type="password" autoComplete="off" spellCheck={false} maxLength={service.maxLength} value={draftKeys[service.field] ?? ''}
                placeholder={snapshot[service.configured] ? 'Key saved' : service.placeholder} disabled={blocked || removeKey}
                aria-invalid={invalidKey || undefined} aria-describedby={invalidKey ? 'map-key-error' : undefined}
                onChange={event => changeKey(event.target.value)} />
            </label>
          </div>
          <div className="station-map-settings__controls">
            <label className="station-map-settings__key-provider">Key provider
              <select value={keyProvider} disabled={Boolean(operation || expectedSave)}
                onChange={event => { setKeyProvider(event.target.value); setTest(null); }}>
                {Object.entries(services).map(([key, item]) => <option key={key} value={key}>{item.label}</option>)}
              </select>
            </label>
            {snapshot[service.configured] && (
              <label className="runtime-admin-page__checkbox-row">
                <input type="checkbox" checked={removeKey} disabled={blocked}
                  onChange={event => changeKey(event.target.checked ? null : '')} />
                Remove saved key
              </label>
            )}
            <a href={service.keysUrl} target="_blank" rel="noreferrer" className="runtime-admin-page__doc-link">{service.label} keys</a>
            <div className="station-map-settings__actions">
              <ActionButton className="runtime-admin-page__action-btn" phase={operation === 'testing' ? 'checking' : 'idle'}
                checkingLabel="Testing…" disabled={Boolean(operation || invalidKey || removeKey || (!candidateKey && !snapshot[service.configured]))}
                onClick={testConnection}>Test connection</ActionButton>
              <ActionButton type="submit" className="runtime-admin-page__action-btn runtime-admin-page__action-btn--primary"
                phase={operation === 'saving' ? 'pending' : operation === 'checking' ? 'checking' : 'idle'}
                pendingLabel="Saving…" checkingLabel="Verifying…" disabled={blocked || !dirty || Boolean(invalidService)}>
                <FaSave aria-hidden="true" /> Save
              </ActionButton>
            </div>
          </div>
          {invalidService && <p id="map-key-error" className="station-map-settings__warning">{invalidService.keyHint}</p>}
          {!snapshot.writable && !notice && <p className="station-map-settings__warning">The station service has read-only access. Check the dashboard settings file on the host.</p>}
          <p className="runtime-admin-page__empty">This browser uses {services[adminMaps.provider]?.label || 'the free map'}. Other open dashboards pick up changes when reloaded.</p>
        </form>
      ) : operation === 'loading' ? <p role="status" className="runtime-admin-page__empty">Reading map settings…</p> : null}
      {notice && <p role={notice.error ? 'alert' : 'status'} className={notice.error ? 'station-map-settings__warning' : 'runtime-admin-page__empty'}>{notice.text}</p>}
      {test && <p role={test.error ? 'alert' : 'status'} className={test.error ? 'station-map-settings__warning' : 'runtime-admin-page__empty'}>{test.text}</p>}
      {isAdmin && (expectedSave || (!operation && (!draft || !snapshot?.writable))) && (
        <div>
          <ActionButton className="runtime-admin-page__action-btn" disabled={Boolean(operation)}
            onClick={() => expectedSave ? verifySettings(expectedSave) : loadSettings()}>
            <FaRedoAlt aria-hidden="true" /> {expectedSave ? 'Check settings' : 'Reload settings'}
          </ActionButton>
        </div>
      )}
    </article>
  );
}
