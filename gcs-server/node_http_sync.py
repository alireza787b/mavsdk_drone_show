"""Synchronous administrative callers keep their requests response contract."""
import asyncio

import httpx
import requests

from node_http import NodeHttpClient

UNREVIEWED_CONNECTION = object()


def connection_revision(hw_id, primary_ip):
    binding = NodeHttpClient(None).for_target(str(hw_id), primary_ip)
    return binding.policy.revision if binding is not None else None


def request_node(method, url, *, hw_id, primary_ip, expected_revision=UNREVIEWED_CONNECTION, **kwargs):
    binding = NodeHttpClient(None).for_target(str(hw_id), primary_ip)
    actual = binding.policy.revision if binding is not None else None
    if expected_revision is not UNREVIEWED_CONNECTION and actual != expected_revision:
        raise requests.ConnectionError('Reviewed aircraft connection changed before submission')
    if binding is None:
        return requests.request(method, url, **kwargs)

    async def perform():
        async with httpx.AsyncClient(timeout=kwargs.get('timeout'), trust_env=False) as client:
            node = NodeHttpClient(client, source=binding.source, port=binding.port,
                                  policy=binding.policy, paths=binding.paths)
            return await node.request(method, url, **kwargs)

    try:
        observed = asyncio.run(perform())
    except httpx.RequestError as exc:
        error = (requests.ConnectTimeout if isinstance(exc, httpx.ConnectTimeout) else
                 requests.ReadTimeout if isinstance(exc, httpx.ReadTimeout) else
                 requests.ConnectionError if isinstance(exc, httpx.ConnectError) else requests.RequestException)
        raise error(str(exc)) from exc
    result = requests.Response()
    result.status_code, result.headers = observed.status_code, requests.structures.CaseInsensitiveDict(observed.headers)
    result._content, result.url = observed.content, str(observed.url)
    result.encoding = observed.encoding
    result.request = requests.Request(method.upper(), url).prepare()
    return result
