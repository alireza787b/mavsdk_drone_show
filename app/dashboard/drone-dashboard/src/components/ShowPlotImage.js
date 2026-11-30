import React from 'react';
import FullSizePlot from './FullSizePlot';
import { useTheme } from '../contexts/ThemeContext';
import { buildShowPlotUrl } from '../services/gcsApiService';

// One reactive renderer for Operate, Setup and the portalled fullscreen view.
// Never invert evidence: aircraft colors must mean the same in both themes.
export default function ShowPlotImage({ filename, plots = {}, style, alt = '', workspace, expandable = false, ...props }) {
  const { theme } = useTheme();
  const selected = plots.variants?.[filename]?.[theme] || filename;
  const url = buildShowPlotUrl(selected, workspace);
  const src = workspace?.source !== 'project' && plots.revision ? `${url}?revision=${encodeURIComponent(plots.revision)}` : url;
  const plot = <img {...props} alt={alt} data-show-plot={filename} data-plot-theme={theme}
    src={src} style={style} />;
  return expandable ? <FullSizePlot src={src} label="show preview">{plot}</FullSizePlot> : plot;
}
