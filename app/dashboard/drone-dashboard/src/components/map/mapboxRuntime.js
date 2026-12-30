import mapboxgl from 'mapbox-gl/dist/mapbox-gl-csp.js';
import 'mapbox-gl/dist/mapbox-gl.css';
// Ship the matching worker as a standalone asset, outside CRA's Babel transform.
// eslint-disable-next-line import/no-webpack-loader-syntax
import workerUrl from '!!file-loader?name=static/media/[name].[contenthash:8].[ext]!mapbox-gl/dist/mapbox-gl-csp-worker.js';

mapboxgl.workerUrl = workerUrl;

export default mapboxgl;
