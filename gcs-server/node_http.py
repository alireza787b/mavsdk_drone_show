"""Explicitly bound node HTTP operations over the caller's existing client pool."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
import math
import time

import httpx

from src.endpoint_paths import (EndpointPaths, EndpointUnavailable, SERVICE_HEADERS,
                                TARGET_HEADERS, identity_headers, verified_read)
from src.endpoint_probe import probe_service_identity
from src.enrollment_endpoints import ServiceIdentity
from src.network_address import host_address

_source = None
_port = None
_UNREVIEWED = object()


def configure_node_routing(source, port):
    global _source, _port
    _source, _port = source, port


class _BoundStream(httpx.AsyncByteStream):
    def __init__(self, stream, current):
        self.stream, self.current = stream, current
        self.closed = False

    async def __aiter__(self):
        iterator = self.stream.__aiter__()
        try:
            while self.current():
                try:
                    chunk = await anext(iterator)
                except StopAsyncIteration:
                    return
                if not self.current():
                    break
                yield chunk
            raise httpx.ReadError('The approved aircraft connection changed during the transfer')
        finally:
            await self.aclose()

    async def aclose(self):
        if not self.closed:
            self.closed = True
            await self.stream.aclose()


class NodeHttpClient:
    """Use for_target before a node operation; never infer a recipient from an IP."""
    def __init__(self, client, *, source=None, port=None, policy=None, paths=None):
        self.client = client
        self.source = source if source is not None else _source
        self.port = port if port is not None else _port
        self.policy = policy
        self.paths = paths
        self._states = {}

    def __getattr__(self, name):
        return getattr(self.client, name)

    def for_target(self, hw_id, primary_ip, *, expected_policy=_UNREVIEWED):
        current = self.source.get(str(hw_id), primary_ip) if self.source is not None else None
        if expected_policy is not _UNREVIEWED and current != expected_policy:
            raise httpx.ConnectError('Reviewed aircraft connection changed before submission')
        if current is None:
            return self.client
        paths = self._states.get(current.hw_id)
        if paths is None or paths.policy != current:
            paths = self._states[current.hw_id] = EndpointPaths(current)
        # A caller holds this exact binding across its operation; revocation never falls back to raw forwarding.
        return NodeHttpClient(self.client, source=self.source, port=self.port, policy=current, paths=paths)

    def _current(self, policy=None):
        policy = self.policy if policy is None else policy
        return self.source.get(policy.hw_id, policy.primary_ip) == policy

    def _url(self, original, address):
        value = httpx.URL(original)
        if (value.scheme != 'http' or value.userinfo or value.port != self.port
                or value.host not in (self.policy.primary_ip, self.policy.backup_ip)):
            raise httpx.ConnectError('Request differs from its reviewed aircraft target')
        return value.copy_with(host=host_address(address))

    def _budget(self, kwargs, request=None):
        value = kwargs.get('timeout', getattr(self.client, 'timeout', None))
        if request is not None and 'timeout' in request.extensions:
            values = request.extensions['timeout']
            value = values.get('read') or values.get('connect') or values.get('pool')
        if isinstance(value, httpx.Timeout):
            value = value.read or value.connect or value.pool
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            raise ValueError("Backup operations require the caller's bounded request timeout")
        return float(value)

    @staticmethod
    def _headers(url, supplied, target):
        headers = httpx.Headers(supplied)
        headers.update(target)
        headers['host'] = url.netloc.decode('ascii')
        return headers

    def _credentialed(self, kwargs):
        names = set(httpx.Headers(getattr(self.client, 'headers', None)))
        names.update(httpx.Headers(kwargs.get('headers')))
        harmless = {'accept', 'accept-encoding', 'cache-control', 'content-type', 'connection',
                    'user-agent', 'range', 'if-none-match', 'if-match', 'x-mds-px4-revisions'}
        return (bool(names - harmless) or bool(getattr(self.client, 'cookies', None)) or bool(kwargs.get('cookies'))
                or getattr(self.client, 'auth', None) is not None or kwargs.get('auth') is not None)

    def _check_response(self, response, identity=None):
        try:
            observed = ServiceIdentity.model_validate({
                field: response.headers.get(header) for field, header in SERVICE_HEADERS.items()})
        except ValueError as exc:
            raise httpx.ReadError('The response did not identify its serving aircraft') from exc
        if (not self._current() or not self.policy.matches_identity(**observed.model_dump(
                include={'hw_id', 'node_uuid', 'runtime_mode'}))
                or (identity is not None and observed.process_boot_id != identity.process_boot_id)):
            raise httpx.ReadError('The response differs from the verified aircraft or serving process')

    async def _choose(self, deadline, delay):
        async def identify(address, remaining):
            # A separate credential-free, byte-bounded probe never inherits owner auth or cookies.
            identity = await probe_service_identity(address, self.port, timeout=remaining)
            if (identity is None or not identity.target_guard or not self.policy.matches_identity(
                    **identity.model_dump(include={'hw_id', 'node_uuid', 'runtime_mode'}))):
                raise EndpointUnavailable('The companion did not verify as the reviewed aircraft')
            return identity
        try:
            return await verified_read(replace(self.paths), identify, deadline=deadline,
                                       current=self._current, recheck_after=delay)
        except EndpointUnavailable as exc:
            raise httpx.ConnectError('No verified path was available before submission') from exc

    def _accepted(self, response, address, budget):
        self.paths.accepted(address, time.monotonic(), recheck_after=budget)
        response.extensions['mds_connection'] = self.paths.observation('http')

    async def request(self, method, url, **kwargs):
        if self.policy is None:
            return await self.client.request(method, url, **kwargs)
        self._url(url, self.policy.primary_ip)
        budget = self._budget(kwargs)
        deadline = time.monotonic() + budget
        if method.upper() not in ('GET', 'HEAD', 'OPTIONS') or self._credentialed(kwargs):
            address, identity = await self._choose(deadline, budget)
            routed = self._url(url, address)
            options = {**kwargs, 'follow_redirects': False,
                       'headers': self._headers(routed, kwargs.get('headers'), identity_headers(identity, target=True))}
            remaining = self._submission_budget(deadline)
            try:
                # Preserve HTTPX phase limits. The outside deadline additionally bounds the complete operation.
                async with asyncio.timeout(remaining):
                    response = await self.client.request(method, routed, **options)
            except TimeoutError as exc:
                raise httpx.ReadTimeout('The submitted request reply is unconfirmed') from exc
            self._check_response(response, identity)
        else:
            async def read(address, remaining):
                target = {key: str(getattr(self.policy, field)) for field, key in TARGET_HEADERS.items()
                          if field != 'process_boot_id'}
                routed = self._url(url, address)
                try:
                    options = {**kwargs, 'follow_redirects': False,
                               'headers': self._headers(routed, kwargs.get('headers'), target)}
                    response = await self.client.request(method, routed, **options)
                    self._check_response(response)
                    # Preserve verified status codes for the existing operation owner.
                    return response
                except httpx.RequestError as exc:
                    raise EndpointUnavailable('Aircraft read unavailable') from exc
            try:
                address, response = await verified_read(self.paths, read, deadline=deadline,
                    current=self._current, recheck_after=budget)
            except EndpointUnavailable as exc:
                raise httpx.ReadTimeout(str(exc)) from exc
        self._accepted(response, address, budget)
        return response

    async def get(self, url, **kwargs): return await self.request('GET', url, **kwargs)
    async def head(self, url, **kwargs): return await self.request('HEAD', url, **kwargs)
    async def options(self, url, **kwargs): return await self.request('OPTIONS', url, **kwargs)
    async def post(self, url, **kwargs): return await self.request('POST', url, **kwargs)
    async def put(self, url, **kwargs): return await self.request('PUT', url, **kwargs)
    async def patch(self, url, **kwargs): return await self.request('PATCH', url, **kwargs)
    async def delete(self, url, **kwargs): return await self.request('DELETE', url, **kwargs)

    def _submission_budget(self, deadline):
        if not self._current():
            raise httpx.ConnectError('Aircraft approval changed before submission')
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise httpx.ConnectTimeout('Verified aircraft request expired before submission')
        return remaining

    async def send(self, request, *, stream=False, **kwargs):
        if self.policy is None:
            return await self.client.send(request, stream=stream, **kwargs)
        self._url(request.url, self.policy.primary_ip)
        budget = self._budget({}, request)
        deadline = time.monotonic() + budget
        address, identity = await self._choose(deadline, budget)
        routed = self._url(request.url, address)
        outgoing = httpx.Request(request.method, routed,
            headers=self._headers(routed, request.headers, identity_headers(identity, target=True)),
            stream=request.stream, extensions=request.extensions)
        remaining = self._submission_budget(deadline)
        response = None
        try:
            options = {**kwargs, 'follow_redirects': False}
            async with asyncio.timeout(remaining):
                response = await self.client.send(outgoing, stream=stream, **options)
            self._check_response(response, identity)
        except TimeoutError as exc:
            if response is not None:
                await response.aclose()
            raise httpx.ReadTimeout('The submitted request reply is unconfirmed', request=outgoing) from exc
        except BaseException:
            if response is not None:
                await response.aclose()
            raise
        self._accepted(response, address, budget)
        if stream:
            response.stream = _BoundStream(response.stream, self._current)
        return response

    @asynccontextmanager
    async def stream(self, method, url, **kwargs):
        if self.policy is None:
            async with self.client.stream(method, url, **kwargs) as response:
                yield response
            return
        send_options = {key: kwargs.pop(key) for key in ('auth', 'follow_redirects') if key in kwargs}
        request = self.client.build_request(method, url, **kwargs)
        response = await self.send(request, stream=True, **send_options)
        try:
            yield response
        finally:
            await response.aclose()


@asynccontextmanager
async def node_http_client(**kwargs):
    async with httpx.AsyncClient(**kwargs) as client:
        yield NodeHttpClient(client)
