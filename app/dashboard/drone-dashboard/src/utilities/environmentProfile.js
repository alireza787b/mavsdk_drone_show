export function downloadJson(filename, payload) {
  const blob = new Blob([`${JSON.stringify(payload, null, 2)}\n`], { type: 'application/json' });
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  URL.revokeObjectURL(url);
}

export function readEnvProfileEntries(rawText, expectedScope, expectedVersion = 1) {
  let payload;
  try {
    payload = JSON.parse(rawText);
  } catch {
    throw new Error('Choose a valid JSON environment profile.');
  }
  if (!payload || payload.kind !== 'mds-env-profile') {
    throw new Error('Profile kind must be mds-env-profile.');
  }
  const versions = Array.isArray(expectedVersion) ? expectedVersion : [expectedVersion];
  if (!versions.includes(payload.version)) {
    throw new Error(`Unsupported profile version. Import a version ${versions.join(' or ')} environment profile.`);
  }
  if (payload.scope !== expectedScope) {
    throw new Error(`Only ${expectedScope.toUpperCase()} env profiles can be imported here.`);
  }
  if (!payload.entries || typeof payload.entries !== 'object' || Array.isArray(payload.entries)) {
    throw new Error('Profile entries must be an object.');
  }
  return payload.entries;
}

export function parseEnvProfile(rawText, expectedScope) {
  const entries = readEnvProfileEntries(rawText, expectedScope);
  for (const [name, value] of Object.entries(entries)) {
    const scalar = typeof value === 'string' || typeof value === 'boolean' || Number.isFinite(value);
    if (!name.trim() || name !== name.trim() || !scalar) {
      throw new Error('Each profile entry needs a setting name and a text, numeric, or boolean value.');
    }
  }
  return entries;
}
