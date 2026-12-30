import mapLib from 'maplibre-gl/dist/maplibre-gl-csp.js';
import 'maplibre-gl/dist/maplibre-gl.css';
// The standalone worker runs outside Webpack. CRA's Babel helpers would require a module loader.
// eslint-disable-next-line import/no-webpack-loader-syntax
import workerUrl from '!!file-loader?name=static/media/[name].[contenthash:8].[ext]!maplibre-gl/dist/maplibre-gl-csp-worker.js';

mapLib.setWorkerUrl(workerUrl);

export { mapLib };
export { Layer, Map, Marker, ScaleControl, Source } from 'react-map-gl/maplibre';
