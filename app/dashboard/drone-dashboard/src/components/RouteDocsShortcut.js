import React from 'react';
import { useLocation } from 'react-router-dom';

import { DocsLink } from './ui';

export default function RouteDocsShortcut() {
  const location = useLocation();

  return (
    <div className="route-docs-shortcut" aria-label="Current page documentation">
      <DocsLink route={location.pathname} compact />
    </div>
  );
}
