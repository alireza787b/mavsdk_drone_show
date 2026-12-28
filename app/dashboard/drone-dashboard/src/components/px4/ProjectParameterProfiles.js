import React, { useEffect, useRef, useState } from 'react';
import { FaSyncAlt } from 'react-icons/fa';
import { ActionIconButton } from '../ui';
import { getProjectParameterProfile, listProjectParameterProfiles } from '../../services/gcsApiService';
import { parameterError } from '../../features/px4-parameters/useParameterWorkspace';
import { profileIdPattern, checkProfileDetail, mdsParameterProfilePayload } from '../../utilities/px4ParameterProfiles';
import { ProfileDetails } from './ProjectProfileDetails';
import ProjectProfileEditor from './ProjectProfileEditor';

export default function ProjectParameterProfiles({ onExport, renderTemplates, onShowProject }) {
  const [workspace, setWorkspace] = useState(null), [selected, setSelected] = useState(null);
  const [editor, setEditor] = useState(null), [busy, setBusy] = useState('library'), [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const epoch = useRef(0);

  const refresh = async () => {
    const current = ++epoch.current;
    setError(''); setNotice(''); setSelected(null); setWorkspace(null); setBusy('library');
    try {
      const { data } = await listProjectParameterProfiles();
      if (!data || !Number.isSafeInteger(data.workspace_generation) || data.workspace_generation < 0
          || !(data.project_id === null || (typeof data.project_id === 'string' && data.project_id))
          || !Array.isArray(data.profiles) || data.profiles.some(row => !profileIdPattern.test(row?.profile_id || '')
            || typeof row.name !== 'string' || !Number.isSafeInteger(row.revision) || row.revision < 1
            || !Number.isSafeInteger(row.entry_count) || row.entry_count < 1)) throw new Error('Invalid project library response.');
      if (current === epoch.current) setWorkspace(data);
    } catch (failure) { if (current === epoch.current) setError(parameterError(failure)); }
    finally { if (current === epoch.current) setBusy(''); }
  };
  useEffect(() => {
    refresh();
    return () => { epoch.current += 1; };
  }, []);

  const inspect = async id => {
    const current = ++epoch.current;
    setError(''); setNotice(''); setSelected(null); setBusy('');
    if (selected?.profile.profile_id === id) return;
    setBusy(id);
    try {
      const { data } = await getProjectParameterProfile(id);
      const detail = checkProfileDetail(data, workspace, id);
      if (current === epoch.current) setSelected(detail);
    } catch (failure) { if (current === epoch.current) setError(parameterError(failure)); }
    finally { if (current === epoch.current) setBusy(''); }
  };

  const saved = detail => {
    const { profile, revision } = detail;
    const updated = { profile_id: profile.profile_id, name: profile.name, revision, entry_count: profile.entries.length };
    setWorkspace(current => ({ ...current, profiles: [...current.profiles.filter(item => item.profile_id !== updated.profile_id), updated]
      .sort((a, b) => a.name.localeCompare(b.name) || a.profile_id.localeCompare(b.profile_id)) }));
    setSelected(detail); setEditor(null); setError(''); setNotice(`Saved to project · revision ${revision}.`);
  };
  if (renderTemplates) return renderTemplates(workspace?.project_id ? template => {
    epoch.current += 1; setBusy(''); setNotice('');
    setEditor({ seed: mdsParameterProfilePayload(template) }); onShowProject();
  } : null);
  return <section className="px4-project-library" aria-label="Project profiles">
    <header className="px4-profile-heading"><div><h2>{workspace?.project_name || 'Project profiles'}</h2>
      {workspace?.project_id && <span>{workspace.profiles.length} saved {workspace.profiles.length === 1 ? 'profile' : 'profiles'}</span>}</div>
      <div className="px4-text-actions">
        {workspace?.project_id && <button type="button" className="operator-button operator-button--primary"
          onClick={() => { epoch.current += 1; setBusy(''); setEditor({}); setNotice(''); }}>New profile</button>}
        <ActionIconButton icon={<FaSyncAlt />} label="Refresh library" title="Refresh library" phase={busy === 'library' ? 'checking' : 'idle'} checkingLabel="Reading library…" onClick={refresh} />
      </div>
    </header>
    {busy === 'library' && <p role="status">Loading project profiles…</p>}
    {error && <p role="alert" className="px4-inline-warning">{error}</p>}
    {notice && <p role="status">{notice}</p>}
    {workspace && !workspace.project_id && <p>Open a saved project in <a href="/mission-config">Mission Config</a> to store profiles here.</p>}
    {workspace?.project_id && !workspace.profiles.length && <p className="px4-library-empty">Create your first profile by entering parameter values or importing a file.</p>}
    {workspace?.profiles.map(item => {
      const active = selected?.profile.profile_id === item.profile_id;
      return <div className="px4-library-item" key={item.profile_id}>
        <button type="button" className="px4-library-row" aria-label={item.name} aria-expanded={active} onClick={() => inspect(item.profile_id)}>
          <span>{item.name}</span><small>{item.entry_count} {item.entry_count === 1 ? 'parameter' : 'parameters'}</small><span aria-hidden="true">{active ? '▾' : '›'}</span>
        </button>
        {busy === item.profile_id && <small role="status">Opening profile…</small>}
        {active && <div className="px4-library-inspection"><div className="px4-text-actions">
          <button type="button" className="operator-button operator-button--ghost" onClick={() => setEditor(selected)}>Edit profile</button>
          <button type="button" className="operator-button operator-button--ghost" onClick={() => onExport(selected.profile)}>Export JSON</button>
        </div><ProfileDetails profile={selected.profile} /></div>}
      </div>;
    })}
    {editor && <ProjectProfileEditor workspace={workspace} seed={editor.seed} original={editor.profile ? editor : null} onSaved={saved} onClose={() => setEditor(null)} />}
  </section>;
}
