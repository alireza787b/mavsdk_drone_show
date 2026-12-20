"""Installation-approved peer routes in a closed receiver ledger, not portable grants."""
from src.enrollment_endpoints import ControlPolicy
from src.network_address import host_address


def canonical_endpoint_policies(values, fleet, *, runtime_mode=None):
    if values is None:
        return None
    if not isinstance(values, (list, tuple)) or len(values) > len(fleet):
        raise ValueError('Endpoint policies must describe members of the selected fleet')
    by_id = {str(row['hw_id']): row for row in fleet}
    policies = []
    identities = set()
    for value in values:
        policy = value if isinstance(value, ControlPolicy) else ControlPolicy.model_validate(value)
        row = by_id.get(policy.hw_id)
        if (row is None or policy.hw_id in identities
                or host_address(row['ip']) != policy.primary_ip or row.get('backup_ip') != policy.backup_ip
                or (runtime_mode is not None and policy.runtime_mode != runtime_mode)):
            raise ValueError('Endpoint approval differs from the selected peer identity or address intent')
        identities.add(policy.hw_id)
        policies.append(policy.model_dump())
    return sorted(policies, key=lambda value: int(value['hw_id'])) or None
