export function mdsParameterProfilePayload(profile) {
  const profileId = String(profile?.profile_id || 'px4-profile').trim() || 'px4-profile';
  return {
    profile_id: profileId,
    name: profile?.name || profileId,
    ...(profile?.description != null && { description: profile.description }),
    recommended_scope: profile?.recommended_scope || 'fleet',
    tags: Array.isArray(profile?.tags) ? profile.tags : [],
    ...(profile?.compatibility != null && { compatibility: profile.compatibility }),
    entries: Array.isArray(profile?.entries) ? profile.entries : [],
  };
}

export function buildMdsParameterProfileFile(profile) {
  const payload = mdsParameterProfilePayload(profile);
  return { filename: `${payload.profile_id}.json`, text: `${JSON.stringify(payload, null, 2)}\n` };
}

export const profileIdPattern = /^[a-z0-9][a-z0-9_.-]{0,79}$/;
const scopes = ['single', 'selected', 'cluster', 'fleet'];

export function readMdsParameterProfile(data) {
  if (typeof data?.profile_id !== 'string' || !profileIdPattern.test(data.profile_id) || typeof data?.name !== 'string' || !data.name.trim()
      || !Array.isArray(data.entries) || !data.entries.length || data.entries.length > 4096
      || (data.tags != null && (!Array.isArray(data.tags) || data.tags.some(tag => typeof tag !== 'string')))
      || (data.recommended_scope != null && !scopes.includes(data.recommended_scope))
      || ['description', 'compatibility'].some(key => data[key] != null && typeof data[key] !== 'string')) {
    throw new Error('Choose an MDS profile JSON file with a valid ID, name and typed parameters.');
  }
  for (const entry of data.entries) {
    if (!entry || typeof entry.name !== 'string' || !['int', 'float', 'custom'].includes(entry.value_type)
        || (entry.component_id != null && !Number.isInteger(entry.component_id))
        || [entry.value, ...(entry.expected_current_value == null ? [] : [entry.expected_current_value])]
          .some(value => entry.value_type === 'custom' ? typeof value !== 'string' : !Number.isFinite(value))) {
      throw new Error('Each profile parameter needs a name, type and matching value.');
    }
  }
  return { ...data, tags: data.tags || [], recommended_scope: data.recommended_scope || 'fleet' };
}

export function checkProfileDetail(data, workspace, id) {
  if (data?.project_id !== workspace.project_id || data?.workspace_generation !== workspace.workspace_generation
      || data?.profile?.profile_id !== id || !Number.isSafeInteger(data.revision) || data.revision < 1) {
    throw new Error('The saved project or profile changed. Refresh the library.');
  }
  return { ...data, profile: readMdsParameterProfile(data.profile) };
}
