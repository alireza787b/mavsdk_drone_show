export function markerHits(id, event) {
  const marker = event.currentTarget;
  const document = marker.ownerDocument;
  const surface = marker.closest('.scene-container, .globe-map-container');
  const hits = document.elementsFromPoint?.(event.clientX, event.clientY) || [];
  const ids = hits.map((element) => element.closest('[data-globe-aircraft]'))
    .filter((hit) => hit && surface?.contains(hit))
    .map((hit) => hit.dataset.globeAircraft);
  return [...new Set([id, ...ids])];
}

export function bindGlobeAircraftMarker(menu, id) {
  return {
    ...menu.bind(id),
    onContextMenu: (event) => menu.bind(markerHits(id, event)).onContextMenu?.(event),
    onPointerDownCapture: (event) => menu.bind(markerHits(id, event)).onPointerDownCapture?.(event),
  };
}
