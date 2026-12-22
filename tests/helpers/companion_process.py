"""Environment boundary for unmanaged companion subprocess fixtures."""


def unmanaged_environment(environment):
    result = dict(environment)
    # The test runner may belong to a real systemd service. Its invocation
    # identity cannot authorize a separate unmanaged fixture as that service.
    result.pop('INVOCATION_ID', None)
    return result
