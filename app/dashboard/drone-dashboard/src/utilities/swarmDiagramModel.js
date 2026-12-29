// Relationship layout only: depth and order never represent aircraft position.
export function swarmDiagramRows(members) {
  const byId = new Map(members.map((member) => [String(member.hw_id), member]));
  const children = new Map();
  members.forEach((member) => {
    const parent = String(member.follow);
    if (parent !== '0' && parent !== String(member.hw_id) && byId.has(parent)) {
      children.set(parent, [...(children.get(parent) || []), member]);
    }
  });
  const rows = [];
  const seen = new Set();
  const visit = (member, depth) => {
    const id = String(member.hw_id);
    if (seen.has(id)) return;
    seen.add(id);
    rows.push({ member, depth });
    (children.get(id) || []).forEach((child) => visit(child, depth + 1));
  };
  members.filter((member) => String(member.follow) === '0' || !byId.has(String(member.follow)))
    .forEach((member) => visit(member, 0));
  // Invalid draft cycles must remain visible and editable.
  members.forEach((member) => visit(member, 0));
  return rows;
}

export function swarmNodeStatus(member, node, { stale = false, hasSession = false, reviewRequired = false, now = Date.now() } = {}) {
  // The journal retains this decision independently of aircraft observation freshness.
  if (reviewRequired) return { label: 'Rejoin required', tone: 'warning', symbol: '!', reviewRequired: true };
  // The cluster preview reports telemetry freshness, not aircraft power or
  // VPN reachability. A missing/stale sample cannot establish "Offline".
  if (!member.available) return { label: 'Telemetry delayed', tone: 'warning', symbol: '?' };
  if (!hasSession) return { label: 'Not following', tone: 'neutral', symbol: '—' };
  if (stale || !node || !Number.isFinite(node.received_at_ms) || now - node.received_at_ms > 15000) {
    // Fresh disarm is enough to rule out live following, not to claim landing.
    // An old session must not leave an idle aircraft permanently Unconfirmed.
    if (member.armed === false) return { label: 'Not following', tone: 'neutral', symbol: '—' };
    return { label: 'Unconfirmed', tone: 'warning', symbol: '?' };
  }
  // Use the reason from the same aircraft report as the phase. Link counters update separately.
  if (node.phase === 'tracking_degraded' && node.detail === 'Waiting for fresh leader position') {
    return { label: 'Waiting for leader data', tone: 'warning', symbol: '…' };
  }
  if (node.phase === 'holding' && /holding while checking stability/.test(node.detail || '')) {
    return { label: 'Data restored · Holding', tone: 'info', symbol: 'Ⅱ' };
  }
  if (node.phase === 'holding' && /automatic rejoin armed/.test(node.detail || '')) {
    return { label: 'Holding · waiting for leader', tone: 'warning', symbol: 'Ⅱ' };
  }
  const phases = {
    ready: ['Joining', 'info', '↗'], active: ['Following', 'success', '✓'], tracking: ['Following', 'success', '✓'],
    acquiring: ['Joining', 'info', '↗'], recovering: ['Joining', 'info', '↗'], settling: ['Joining', 'info', '↗'],
    tracking_degraded: ['Data delayed', 'warning', '!'], holding: ['Paused', 'warning', 'Ⅱ'],
    takeover: ['Pilot control', 'info', 'Ⅱ'], stopped: ['Stopped', 'neutral', '—'],
    failed: ['Failed', 'danger', '!'],
  };
  const [label, tone, symbol] = phases[node.phase] || ['Unconfirmed', 'warning', '?'];
  const tracking = ['active', 'tracking'].includes(node.phase);
  return { label: tracking && String(member.follow) === '0' ? 'Leading' : label, tone, symbol,
    ...(tracking && { tracking: true }) };
}
