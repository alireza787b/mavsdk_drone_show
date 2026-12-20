"""Cached read view of the existing station approval owner, never a second registry."""
from __future__ import annotations

import sqlite3
from types import MappingProxyType


class StationEndpointPolicies:
    def __init__(self, registry):
        self.registry = registry
        self._stamp = None
        self._policies = MappingProxyType({})

    def _identity(self):
        store = self.registry._station_store
        if store is None:
            return None
        stat = store.path.stat()
        return (str(store.path), store.mode, stat.st_dev, stat.st_ino, stat.st_size,
                stat.st_mtime_ns, stat.st_ctime_ns, self.registry.connection_claim_epoch())

    def snapshot(self):
        # Use Enrollment's lock for both live claims and the cache. Neither a
        # heartbeat nor a station write may leave an older eligibility result current.
        with self.registry._lock:
            try:
                before = self._identity()
                if before is None:
                    self._stamp, self._policies = None, MappingProxyType({})
                elif before != self._stamp:
                    # A field-private address proved by its enrolled peer is
                    # delivered to native peers, not claimed reachable by this GCS.
                    value = {hw: policy for hw, policy in self.registry.control_policy_snapshot().items()
                             if policy.proof_mode == 'direct'}
                    if self._identity() != before:
                        self._stamp, self._policies = None, MappingProxyType({})
                    else:
                        self._stamp, self._policies = before, MappingProxyType(value)
            except (OSError, ValueError, RuntimeError, sqlite3.Error):
                self._stamp, self._policies = None, MappingProxyType({})
            return self._policies

    def get(self, hw_id, primary_ip):
        policy = self.snapshot().get(str(hw_id))
        return policy if policy and policy.primary_ip == primary_ip else None

    def for_address(self, address):
        return next((policy for policy in self.snapshot().values()
                     if address in (policy.primary_ip, policy.backup_ip)), None)
