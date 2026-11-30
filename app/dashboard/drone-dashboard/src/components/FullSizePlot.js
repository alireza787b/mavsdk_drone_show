import React from 'react';
import { MdOpenInFull } from 'react-icons/md';

// The original image opens in the browser's image viewer, including pinch zoom.
export default function FullSizePlot({ src, label, children }) {
  return <a className="show-design__full-size" href={src} target="_blank" rel="noreferrer"
    aria-label={`Open full-size ${label} in a new tab`}>
    {children}<span aria-hidden="true"><MdOpenInFull /></span>
  </a>;
}
