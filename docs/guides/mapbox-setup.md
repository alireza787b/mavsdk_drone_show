# Mapbox Setup

MDS works without Mapbox. When no token is configured, map views use the
Leaflet tile fallback. Add a Mapbox token only when you want Mapbox satellite,
terrain, and drawing features.

## Configure The Dashboard

On an installed station, open the file named by `MDS_DASHBOARD_ENV_FILE` in the GCS environment. The default is `/etc/mds/dashboard.env`. Set the public token once.

```dotenv
REACT_APP_MAPBOX_ACCESS_TOKEN=pk.YOUR_PUBLIC_TOKEN
```

Restart the dashboard and reload the browser. To select Leaflet with a token already configured, set `REACT_APP_MAP_PROVIDER=leaflet`. Clear that setting to return to automatic selection. The interactive GCS installer also accepts a public token on first setup. [Dashboard settings](gcs-setup.md#application-configuration)

For standalone frontend development, put the same key in `app/dashboard/drone-dashboard/.env` and restart the development server or rebuild the static bundle.

## Operational Notes

- Keep Mapbox tokens out of commits.
- Use a token scoped to public styles/tiles, not a broad account token.
- The UI falls back to Leaflet automatically if the token is missing or
  unreachable.
- Leaflet map views default to the Esri satellite layer. If that tile provider
  fails at runtime, the shared map wrapper automatically switches to
  OpenStreetMap instead of leaving a blank map.
- A missing-token warning in the map view is not a flight blocker; it only
  means Mapbox-specific map features are unavailable.

## Tactical Fleet Map Behavior

Globe uses the same live telemetry model for the 3D
scene, Mapbox map, and Leaflet fallback map:

- live drone markers use the `marker_color` value from Mission Config when it
  is set;
- clicking a marker, or a drone chip above the view, opens a compact tactical
  card with altitude, distance home, battery, GPS, mission/follow state, and
  icon-only quick controls for takeoff/RTL/precision jog where the drone state
  permits those actions;
- open the aircraft menu with the **Actions** button beside a chip, right-click,
  long press, or Shift+F10. When map or scene markers overlap, choose the aircraft
  by identity first. Formation actions open that aircraft in Smart Swarm for review;
- the page prefers the canonical `/ws/telemetry` WebSocket stream and falls
  back to HTTP polling if WebSocket transport is unavailable;
- update cadence is adaptive: small active fleets stay near 1 Hz, larger fleets
  and constrained/browser-save-data links back off, and hidden browser tabs slow
  down further to reduce bandwidth and CPU load.
