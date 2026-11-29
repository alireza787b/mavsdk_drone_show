// Keep canonical comparison consistent with src/network_address.py.
export function canonicalHost(address, ipv4Only = false) {
  if (typeof address !== 'string' || !address || address !== address.trim()) return null;
  const ipv4 = address.split('.').length === 4 && address.split('.').every(
    part => /^(0|[1-9]\d{0,2})$/.test(part) && Number(part) <= 255);
  if (ipv4) return address;
  if (ipv4Only || /^[0-9.]+$/.test(address)) return null;
  if (address.includes(':')) {
    if (/[^0-9a-f:.]/i.test(address)) return null;
    try {
      return new URL('http://[' + address + ']').hostname.slice(1, -1);
    } catch {
      return null;
    }
  }
  const hostname = address.endsWith('.') ? address.slice(0, -1) : address;
  const label = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/i;
  if (hostname.length > 253 || !hostname.split('.').every(part => label.test(part))) return null;
  return hostname.toLowerCase();
}
