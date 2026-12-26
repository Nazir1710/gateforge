import asyncio
import gzip
import unittest
from unittest.mock import patch

import httpx
from support import UNLIMITED, make_key

from gateforge.main import create_app
from gateforge.proxy import MAX_BODY, MAX_RESPONSE

PROXY = "/proxy/demo/"


class TrackedStream(httpx.AsyncByteStream):
    def __init__(self, chunks=(), error=None):
        self.chunks = chunks
        self.error = error
        self.chunks_read = 0
        self.closed = False

    async def __aiter__(self):
        for chunk in self.chunks:
            self.chunks_read += 1
            yield chunk
        if self.error is not None:
            raise self.error

    async def aclose(self):
        self.closed = True


class GatewayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.requests = []
        self.reply = self.echo
        api_key, record = make_key()
        self.auth = {"X-API-Key": api_key}
        self.app = create_app({"demo": "http://example.test/base%20path/"},
                              httpx.MockTransport(self.upstream),
                              api_keys=[record], rate_limit=UNLIMITED)
        # A single slot makes admission and release deterministic in tests.
        with patch("gateforge.main.MAX_IN_FLIGHT", 1):
            await self.enterAsyncContext(self.app.router.lifespan_context(self.app))
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://gateway.test",
            headers=self.auth,
        ))

    async def upstream(self, request):
        self.requests.append(request)
        return await self.reply(request)

    async def echo(self, request):
        return httpx.Response(201, stream=TrackedStream([request.content]), headers=[
            ("Content-Type", "application/octet-stream"),
            ("Connection", "x-private"),
            ("Connection", "x-other"),
            ("X-Private", "remove"),
            ("X-Other", "remove"),
            ("X-Demo", "keep"),
        ])

    async def test_health_and_openapi(self):
        response = await self.client.get("/health")
        self.assertEqual(response.json(), {"status": "ok", "version": "0.2.0"})
        schema = (await self.client.get("/openapi.json")).json()
        operations = schema["paths"]["/proxy/{service}/{path}"]
        self.assertEqual(set(operations), {"get", "head", "post", "put", "patch", "delete", "options"})
        self.assertEqual(len({op["operationId"] for op in operations.values()}), len(operations))
        self.assertEqual(self.requests, [])

    async def test_forward_preserves_path_query_method_and_body(self):
        response = await self.client.post(PROXY + "caf%C3%A9/spaced%20name?key=1&key=2&x=%2F+%20&empty=",
                                          content=b"\x00hello\xff")
        request, = self.requests
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.url.raw_path,
                         b"/base%20path/caf%C3%A9/spaced%20name?key=1&key=2&x=%2F+%20&empty=")
        self.assertEqual(request.headers["content-length"], "7")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.content, b"\x00hello\xff")
        self.assertEqual(response.headers["content-length"], "7")

    async def test_empty_suffix_and_supported_methods(self):
        for method in ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
            with self.subTest(method=method):
                response = await self.client.request(method, PROXY)
                self.assertEqual(response.status_code, 201)
                self.assertEqual(self.requests[-1].url.raw_path, b"/base%20path/")
                self.assertEqual(self.requests[-1].method, method)

    async def test_unsupported_method_returns_all_allowed_methods(self):
        response = await self.client.request("TRACE", PROXY)
        self.assertEqual(response.status_code, 405)
        self.assertEqual(set(response.headers["allow"].split(", ")),
                         {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})
        self.assertEqual(self.requests, [])

    async def test_hop_by_hop_and_trust_headers(self):
        response = await self.client.get(PROXY, headers=[
            ("Host", "client-value.test"),
            ("Forwarded", "for=unknown"),
            ("X-Forwarded-For", "unknown"),
            ("X-Forwarded-Host", "client-value.test"),
            ("X-Real-IP", "192.0.2.1"),
            ("X-Original-URL", "/original"),
            ("X-Rewrite-URL", "/rewritten"),
            ("Accept-Encoding", "gzip"),
            ("Connection", "X-First, x-second"),
            ("Connection", "X-Third"),
            ("X-First", "remove"),
            ("X-Second", "remove"),
            ("X-Third", "remove"),
            ("Expect", "100-continue"),
            ("TE", "trailers"),
            ("Proxy-Authorization", "test-value"),
            ("Via", "1.1 edge"),
            ("X-End-To-End", "one"),
            ("X-End-To-End", "two"),
        ])
        request, = self.requests
        self.assertEqual(request.headers["host"], "example.test")
        self.assertEqual(request.headers["accept-encoding"], "identity")
        self.assertEqual(request.headers.get_list("x-end-to-end"), ["one", "two"])
        self.assertEqual(request.headers.get_list("via"), ["1.1 edge", "1.1 gateforge"])
        for key in ("forwarded", "x-forwarded-for", "x-forwarded-host", "x-real-ip", "x-original-url",
                    "x-rewrite-url", "connection", "x-first", "x-second", "x-third", "expect", "te",
                    "proxy-authorization"):
            self.assertNotIn(key, request.headers)
        for key in ("connection", "x-private", "x-other"):
            self.assertNotIn(key, response.headers)
        self.assertEqual(response.headers["x-demo"], "keep")

    async def test_cookie_isolation_and_duplicate_set_cookie(self):
        async def issue_cookies(request):
            return httpx.Response(200, stream=TrackedStream(), headers=[
                ("Set-Cookie", "session=upstream; Path=/"),
                ("Set-Cookie", "theme=dark; Path=/"),
            ])

        self.reply = issue_cookies
        response = await self.client.get(PROXY, headers={"Cookie": "session=caller"})
        self.assertEqual(response.headers.get_list("set-cookie"),
                         ["session=upstream; Path=/", "theme=dark; Path=/"])
        self.client.cookies.clear()
        await self.client.get(PROXY)
        self.assertEqual(self.requests[0].headers["cookie"], "session=caller")
        self.assertNotIn("cookie", self.requests[1].headers)
        self.assertEqual(len(self.app.state.client.cookies), 0)

    async def test_redirect_is_relayed_without_following(self):
        async def redirect(request):
            return httpx.Response(302, stream=TrackedStream(), headers={"Location": "https://elsewhere.test/"})

        self.reply = redirect
        response = await self.client.get(PROXY, follow_redirects=False)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["location"], "https://elsewhere.test/")
        self.assertEqual(len(self.requests), 1)

    async def test_unknown_service_and_rejected_paths_do_not_reach_upstream(self):
        self.assertEqual((await self.client.get("/proxy/missing/echo")).status_code, 404)
        for suffix in ("%2e%2e/name", "%252e%252e/name", "x%5Cy", "x%3By", "/name", "%00name"):
            with self.subTest(suffix=suffix):
                response = await self.client.get(PROXY + suffix)
                self.assertEqual(response.status_code, 400)
        self.assertEqual(self.requests, [])

    async def test_request_body_at_limit(self):
        async def chunks():
            yield b"a" * (MAX_BODY - 1)
            yield b"b"

        response = await self.client.post(PROXY, content=chunks())
        self.assertEqual(response.status_code, 201)
        self.assertEqual(len(self.requests[0].content), MAX_BODY)
        self.assertTrue(self.requests[0].content.endswith(b"b"))

    async def test_declared_oversize_is_rejected_without_reading(self):
        async def chunks():
            self.fail("An oversized Content-Length should prevent a body read")
            yield b""

        response = await self.client.post(PROXY, content=chunks(),
                                          headers={"Content-Length": str(MAX_BODY + 1)})
        self.assertEqual(response.status_code, 413)
        self.assertEqual(self.requests, [])

    async def test_streamed_oversize_is_rejected_even_without_length(self):
        async def chunks():
            yield b"a" * MAX_BODY
            yield b"b"

        response = await self.client.post(PROXY, content=chunks())
        self.assertEqual(response.status_code, 413)
        self.assertEqual(self.requests, [])

    async def test_request_body_deadline_and_slot_recovery(self):
        async def chunks():
            yield b"first"
            await asyncio.Event().wait()

        with patch("gateforge.proxy.BODY_DEADLINE", 0):
            response = await self.client.post(PROXY, content=chunks())
        self.assertEqual(response.status_code, 408)
        self.assertEqual(self.requests, [])
        self.assertEqual((await self.client.get(PROXY)).status_code, 201)

    async def test_client_disconnect_aborts_before_forwarding(self):
        async def disconnecting_app(scope, receive, send):
            async def disconnect():
                return {"type": "http.disconnect"}

            await self.app(scope, disconnect, send)

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=disconnecting_app),
                                     base_url="http://gateway.test", headers=self.auth) as client:
            response = await client.post(PROXY)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.requests, [])

    async def test_upstream_timeout_connection_and_pool_errors(self):
        for error, status in ((httpx.ReadTimeout, 504), (httpx.ConnectError, 502), (httpx.PoolTimeout, 503)):
            with self.subTest(error=error.__name__):
                async def fail(request):
                    raise error("internal details")

                self.reply = fail
                response = await self.client.get(PROXY)
                self.assertEqual(response.status_code, status)
                self.assertNotIn("internal details", response.text)

    async def test_total_upstream_deadline_covers_response_body(self):
        class StalledStream(TrackedStream):
            async def __aiter__(self):
                yield b"first"
                await asyncio.Event().wait()

        stream = StalledStream()

        async def slow_reply(request):
            return httpx.Response(200, stream=stream)

        self.reply = slow_reply
        with patch("gateforge.proxy.UPSTREAM_DEADLINE", 0):
            response = await self.client.get(PROXY)
        self.assertEqual(response.status_code, 504)
        self.assertTrue(stream.closed)

    async def test_oversize_response_closes_stream_without_returning_partial_data(self):
        for declared in (False, True):
            with self.subTest(declared=declared):
                stream = TrackedStream([b"a" * MAX_RESPONSE, b"b"])

                async def oversize_reply(request):
                    headers = {"Content-Length": str(MAX_RESPONSE + 1)} if declared else {}
                    return httpx.Response(200, stream=stream, headers=headers)

                self.reply = oversize_reply
                response = await self.client.get(PROXY)
                self.assertEqual(response.status_code, 502)
                self.assertEqual(response.json(), {"detail": "Upstream response too large"})
                self.assertTrue(stream.closed)
                self.assertEqual(stream.chunks_read, 0 if declared else 2)

    async def test_response_at_limit(self):
        stream = TrackedStream([b"a" * (MAX_RESPONSE - 1), b"b"])

        async def large_reply(request):
            return httpx.Response(200, stream=stream)

        self.reply = large_reply
        response = await self.client.get(PROXY)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.content), MAX_RESPONSE)
        self.assertTrue(response.content.endswith(b"b"))
        self.assertTrue(stream.closed)

    async def test_upstream_read_error_closes_stream(self):
        stream = TrackedStream([b"partial"], httpx.ReadError("interrupted"))

        async def broken_reply(request):
            return httpx.Response(200, stream=stream)

        self.reply = broken_reply
        response = await self.client.get(PROXY)
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json(), {"detail": "Upstream unavailable"})
        self.assertTrue(stream.closed)

    async def test_compressed_response_keeps_wire_encoding(self):
        compressed = gzip.compress(b"payload")

        async def compressed_reply(request):
            return httpx.Response(200, stream=TrackedStream([compressed]), headers={"Content-Encoding": "gzip"})

        self.reply = compressed_reply
        async with self.client.stream("GET", PROXY) as response:
            self.assertEqual(response.headers["content-encoding"], "gzip")
            self.assertEqual(response.headers["content-length"], str(len(compressed)))
            self.assertEqual(b"".join([chunk async for chunk in response.aiter_raw()]), compressed)

    async def test_head_and_no_content_statuses_skip_upstream_body(self):
        for method, status, expected_length in (("HEAD", 200, "9999999"), ("HEAD", 200, None),
                                                ("GET", 204, None), ("GET", 205, "0"),
                                                ("GET", 304, "9999999")):
            with self.subTest(method=method, status=status, length=expected_length):
                stream = TrackedStream([b"unread"])

                async def reply(request):
                    headers = {"Content-Length": "9999999"} if expected_length is not None else {}
                    return httpx.Response(status, stream=stream, headers=headers)

                self.reply = reply
                response = await self.client.request(method, PROXY)
                self.assertEqual(response.status_code, status)
                self.assertEqual(response.content, b"")
                self.assertEqual(response.headers.get("content-length"), expected_length)
                self.assertEqual(stream.chunks_read, 0)
                self.assertTrue(stream.closed)

    async def test_concurrency_limit_covers_downstream_send_and_leaves_health_available(self):
        sending = asyncio.Event()
        release = asyncio.Event()

        async def slow_client_app(scope, receive, send):
            async def delayed_send(message):
                if message["type"] == "http.response.body":
                    sending.set()
                    await release.wait()
                await send(message)

            await self.app(scope, receive, delayed_send)

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=slow_client_app),
                                     base_url="http://gateway.test", headers=self.auth) as slow_client:
            pending = asyncio.create_task(slow_client.get(PROXY))
            try:
                await asyncio.wait_for(sending.wait(), timeout=2)
                self.assertEqual((await self.client.get(PROXY)).status_code, 503)
                self.assertEqual((await self.client.get("/health")).status_code, 200)
                self.assertEqual(len(self.requests), 1)
            finally:
                release.set()
                await pending
        self.assertEqual((await self.client.get(PROXY)).status_code, 201)
