import React from 'react';
import { MdFileDownload } from 'react-icons/md';
import { buildShowDownloadUrl } from '../services/gcsApiService';

export default function ExportSection({ workspace }) {
  const formats = workspace.source === 'project'
    ? [['source', 'Original ZIP'], ['raw', 'Source CSVs'], ['processed', 'Processed CSVs']]
    : [['raw', 'Source CSVs'], ['processed', 'Processed CSVs']];
  return <details className="show-design__disclosure">
    <summary>Downloads</summary>
    <div className="show-design__actions">
      {formats.map(([format, label]) => <a key={format} href={buildShowDownloadUrl(format, workspace)}>
        <MdFileDownload aria-hidden="true" />{label}</a>)}
    </div>
  </details>;
}
