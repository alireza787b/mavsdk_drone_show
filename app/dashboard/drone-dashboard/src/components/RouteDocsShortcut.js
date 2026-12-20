import React from 'react';
import { useLocation } from 'react-router-dom';

import { DocsLink } from './ui';
import { getRouteDoc } from '../config/routeDocs';

export default function RouteDocsShortcut({ pageGuide }) {
  const location = useLocation();
  const currentGuide = pageGuide?.doc === getRouteDoc(location.pathname) ? pageGuide : null;

  return (
    <div className="route-docs-shortcut" aria-label="Current page documentation">
      <DocsLink route={location.pathname} compact {...currentGuide} />
    </div>
  );
}
