# Map settings

Open **Overview → Map** or **Globe → Map**. Both work without a paid
provider. Free map uses Leaflet with the station's selected tile service.
Map tiles require access to that service. The separate **Scene** view shows
the formation in metres without a basemap.

## Set up MapTiler terrain

1. Sign in as a station administrator. Open **Layers → Map settings** in
   Overview or Globe. You can also reach **Maps** in **Runtime**.
2. Select **MapTiler** as the default provider. Enter a public
   [MapTiler API key](https://cloud.maptiler.com/account/keys/) in the
   MapTiler field. Limit the key to your dashboard origins using
   [MapTiler key controls](https://docs.maptiler.com/guides/developer/credentials/api-key/).
   Never paste a service token. Browser map keys are visible to clients.
3. Choose a basemap, select **Test connection**, then **Save**. Wait for
   verification. Reload other open dashboards.
4. In **Overview → Map** or **Globe → Map**, open **Layers** and enable
   **3D terrain**. This tilts the camera and loads elevation tiles.
   Use **Reset north and pitch** to look straight down again.
   Terrain is a visual reference only. Use flight telemetry for altitude.

Automatic selection tries Mapbox first when both services are configured.
A browser can choose a different available provider in Layers. The free
map is flat. The separate Scene view works without external tiles.

## Set up Mapbox once for the station

1. Sign in as a station administrator. Open **Runtime → Maps**, or choose
   **Layers → Map settings** on either fleet map.
2. Get a [public Mapbox token](https://console.mapbox.com/account/access-tokens/).
   Create a token for the dashboard with public map read permissions. Restrict
   it to the browser addresses used by your operators, including the correct
   scheme and port. See [Mapbox token guidance](https://docs.mapbox.com/help/dive-deeper/access-tokens/).
3. Select **Mapbox**, enter the public token beginning with `pk.`, and test
   the connection. A secret token beginning with `sk.` must stay off the dashboard.
   Every browser rendering Mapbox can see the public token.
4. Choose the default map style and the free layer to use when the service is
   unavailable. Save the settings. Reload other open dashboards to pick up the
   station defaults. Existing local map choices can override the default.
5. Open **Layers** on the map. Verify the provider and inspect the background
   imagery as well as aircraft positions. A layer failure does not indicate
   lost aircraft telemetry. Keep the provider's attribution visible.

If access is denied, check the token, allowed browser URLs and style permissions.
If the map is blank, try a free layer and check the tile service connection.
When the free layer also fails, aircraft data can still update over a blank
background. Use **Fit** after moving the camera. Dragging, filtering or
inspecting a marker never changes the reviewed command recipients.

## Managed installations

The setting belongs to the station and stays outside Git. The managed dashboard
reads public settings from the absolute path in `MDS_DASHBOARD_ENV_FILE`.
New installations normally use `/etc/mds/dashboard/dashboard.env`. Existing
installations can retain `/etc/mds/dashboard.env` or a custom binding.
Saving map choices does not require rebuilding React or restarting flight services.

The file may contain the following public keys. Preserve any unrelated
dashboard entries, particularly API host and port settings.

```dotenv
REACT_APP_MAP_PROVIDER=auto
REACT_APP_MAPTILER_KEY=YOUR_PUBLIC_KEY
REACT_APP_MAPTILER_DEFAULT_STYLE=hybrid
REACT_APP_MAP_DEFAULT_LAYER=esriSatellite
REACT_APP_MAPBOX_DEFAULT_STYLE=satellite-streets-v12
```

For Mapbox, replace the two MapTiler entries with
`REACT_APP_MAPBOX_ACCESS_TOKEN=pk.YOUR_PUBLIC_TOKEN`.
Choose `leaflet` to stay on the free map even with a token installed. A managed
station needs an authenticated administrator and safe write access for the
service to replace its settings file. If the binding is read-only, have the
station administrator review ownership and installer settings. Avoid granting
the service write access to the whole system configuration directory.

For a standalone frontend development build, set the same public keys in
`app/dashboard/drone-dashboard/.env` and restart the development server.
Keep tokens out of commits, support bundles and screenshots.

[Operator guide](dashboard-operator.md#fleet-map) · [Configuration sources](runtime-config-sources.md)
