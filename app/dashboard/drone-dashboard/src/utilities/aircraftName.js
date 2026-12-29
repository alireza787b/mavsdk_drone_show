const text = value => String(value ?? '').trim();
const alias = m => text(m?.callsign) || text(m?.operator_alias) || text(m?.alias?.value ?? m?.alias);
const hardware = m => text(m?.hw_id ?? m?.hw_ID ?? m?.id);

export function aircraftLabels(members) {
  const counts = new Map();
  for (const member of members) {
    const key = alias(member).toLocaleLowerCase();
    counts.set(key, (counts.get(key) || 0) + 1);
  }
  return members.map(member => label(member, counts.get(alias(member).toLocaleLowerCase()) > 1));
}

export function aircraftName(member, members = []) {
  const name = alias(member).toLocaleLowerCase();
  const id = hardware(member);
  return label(member, name && Array.isArray(members) && members.some(other =>
    hardware(other) !== id && alias(other).toLocaleLowerCase() === name));
}

function label(member, duplicate) {
  const id = hardware(member);
  const slot = text(member?.pos_id ?? member?.identity?.posId);
  const name = alias(member);
  const hw = id ? `H${id}` : '';
  if (!name) return [slot && slot !== '0' && `P${slot}`, hw].filter(Boolean).join(' · ') || 'Aircraft';
  return duplicate && hw ? `${name} · ${hw}` : name;
}
