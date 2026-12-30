import React, { createContext, useCallback, useContext, useEffect, useState } from 'react';
import {
  checkMapboxConnection,
  checkMapTilerConnection,
  MAP_PROVIDERS,
  MAP_SETTINGS_CHANGE_EVENT,
  PROVIDER_STORAGE_KEY,
  readMapSettings,
} from '../config/mapConfig';

const MapContext = createContext(null);
const { LEAFLET, MAPBOX, MAPTILER } = MAP_PROVIDERS;

function readProviderPreference() {
  try {
    const saved = localStorage.getItem(PROVIDER_STORAGE_KEY);
    if (Object.values(MAP_PROVIDERS).includes(saved)) return saved;
  } catch { /* Browser storage can be disabled. */ }
  return null;
}

function selectProvider(settings, browserPreference, automatic) {
  if (settings.providerPreference === LEAFLET) return LEAFLET;
  if (browserPreference) return browserPreference;
  return settings.providerPreference === 'auto' ? automatic : settings.providerPreference;
}

export function useMapContext() {
  const context = useContext(MapContext);
  if (context) return context;
  const settings = readMapSettings();
  const isMapboxAvailable = settings.providerPreference !== LEAFLET && Boolean(settings.mapboxToken);
  const isMapTilerAvailable = settings.providerPreference !== LEAFLET && Boolean(settings.maptilerToken);
  const selectedProvider = selectProvider(settings, null, isMapboxAvailable ? MAPBOX : isMapTilerAvailable ? MAPTILER : LEAFLET);
  const provider = (selectedProvider === MAPBOX && isMapboxAvailable) || (selectedProvider === MAPTILER && isMapTilerAvailable)
    ? selectedProvider : LEAFLET;
  return {
    ...settings,
    provider,
    selectedProvider,
    setProvider: () => {},
    resetProvider: () => {},
    isMapboxAvailable,
    isMapTilerAvailable,
    terrainAvailable: provider !== LEAFLET,
    isLoading: false,
    fallbackReason: null,
  };
}

function useMapConnection(check, token, style) {
  const [connection, setConnection] = useState(null);
  useEffect(() => {
    if (!token) return undefined;
    const controller = new AbortController();
    let active = true;
    check(token, style, controller).then(result => {
      if (active) setConnection({ ...result, token, style });
    });
    return () => {
      active = false;
      controller.abort();
    };
  }, [check, token, style]);
  return token && connection?.token === token && connection.style === style ? connection : null;
}

export function MapProvider({ children }) {
  const [settings, setSettings] = useState(readMapSettings);
  const [browserPreference, setBrowserPreference] = useState(readProviderPreference);
  const { providerPreference, mapboxToken, mapboxStyle, maptilerToken, maptilerStyle } = settings;
  const mapbox = useMapConnection(checkMapboxConnection, providerPreference !== LEAFLET && mapboxToken, mapboxStyle);
  const maptiler = useMapConnection(checkMapTilerConnection, providerPreference !== LEAFLET && maptilerToken, maptilerStyle);

  useEffect(() => {
    const refresh = () => setSettings(readMapSettings());
    window.addEventListener(MAP_SETTINGS_CHANGE_EVENT, refresh);
    return () => window.removeEventListener(MAP_SETTINGS_CHANGE_EVENT, refresh);
  }, []);

  const isMapboxAvailable = Boolean(mapbox?.available);
  const isMapTilerAvailable = Boolean(maptiler?.available);
  const enhancedProviders = [
    { name: MAPBOX, token: mapboxToken, connection: mapbox },
    { name: MAPTILER, token: maptilerToken, connection: maptiler },
  ];
  const automatic = enhancedProviders.find(item => item.token && item.connection?.available !== false)
    || enhancedProviders.find(item => item.token);
  const selectedProvider = selectProvider(settings, browserPreference, automatic?.name || LEAFLET);
  const selectedConnection = selectedProvider === MAPBOX ? mapbox : selectedProvider === MAPTILER ? maptiler : null;
  const selectedToken = selectedProvider === MAPBOX ? mapboxToken : selectedProvider === MAPTILER ? maptilerToken : '';
  const provider = selectedConnection?.available ? selectedProvider : LEAFLET;

  const setProvider = useCallback((next) => {
    if (!(next === LEAFLET || (next === MAPBOX && isMapboxAvailable) || (next === MAPTILER && isMapTilerAvailable))) return;
    setBrowserPreference(next);
    try { localStorage.setItem(PROVIDER_STORAGE_KEY, next); } catch { /* Keep the in-memory choice. */ }
  }, [isMapboxAvailable, isMapTilerAvailable]);

  const resetProvider = useCallback(() => {
    setBrowserPreference(null);
    try { localStorage.removeItem(PROVIDER_STORAGE_KEY); } catch { /* Keep the in-memory choice. */ }
  }, []);

  const fallbackReason = selectedProvider === LEAFLET ? null
    : selectedConnection?.reason || (!selectedToken ? 'No public API key configured.' : null);

  return (
    <MapContext.Provider value={{
      ...settings,
      provider,
      selectedProvider,
      setProvider,
      resetProvider,
      isMapboxAvailable,
      isMapTilerAvailable,
      isLoading: Boolean(selectedToken && !selectedConnection),
      terrainAvailable: provider !== LEAFLET,
      fallbackReason,
    }}>
      {children}
    </MapContext.Provider>
  );
}

export default MapContext;
