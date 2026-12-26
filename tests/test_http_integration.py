import asyncio
import socket
import unittest
from contextlib import AsyncExitStack, asynccontextmanager
from unittest.mock import patch

import httpx
import uvicorn
from fastapi import FastAPI
from support import UNLIMITED, make_key

from examples.upstream import app as demo_app
from gateforge.main import create_app


@asynccontextmanager
async def serve_locally(app, port=0):
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", port))
        config = uvicorn.Config(app, lifespan="on", proxy_headers=False, access_log=False,
                                log_level="error", timeout_graceful_shutdown=2)
        server = uvicorn.Server(config)
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    if task.done():
                        await task
                        raise RuntimeError("Uvicorn exited before startup")
                    await asyncio.sleep(0.01)
            yield f"http://127.0.0.1:{listener.getsockname()[1]}"
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, timeout=5)


class HTTPIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_gateway_forwards_and_reuses_upstream_tcp_connection(self):
        upstream_peers = []

        async def sample(scope, receive, send):
            if scope["type"] == "http":
                upstream_peers.append(scope["client"])

            async def add_cookies(message):
                if message["type"] == "http.response.start":
                    message["headers"] += [(b"set-cookie", b"one=1"), (b"set-cookie", b"two=2")]
                await send(message)

            await demo_app(scope, receive, add_cookies)

        async with serve_locally(sample) as upstream:
            api_key, record = make_key(services=("demo",))
            scrape_key, scrape_record = make_key("prometheus", (), metrics=True)
            app = create_app({"demo": upstream}, api_keys=[record, scrape_record])
            with patch.dict("os.environ", {"HTTP_PROXY": "http://127.0.0.1:1", "NO_PROXY": ""}):
                async with serve_locally(app) as gateway:
                    pooled_client = app.state.client
                    async with httpx.AsyncClient(base_url=gateway, trust_env=False,
                                                 headers={"X-API-Key": api_key}) as client:
                        self.assertEqual((await client.get("/health")).json()["status"], "ok")
                        response = await client.post("/proxy/demo/echo?x=1&x=2", content=b"hello")
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual(response.json(), {
                            "method": "POST", "query": [["x", "1"], ["x", "2"]], "body": "hello",
                        })
                        self.assertEqual(len(response.headers.get_list("date")), 1)
                        self.assertEqual(len(response.headers.get_list("server")), 1)
                        self.assertEqual(response.headers.get_list("set-cookie"), ["one=1", "two=2"])
                        empty_query = await client.get("/proxy/demo/echo")
                        self.assertEqual(empty_query.json()["query"], [])
                        scrape = await client.get("/metrics", headers={"X-API-Key": scrape_key})
                        self.assertEqual(scrape.status_code, 200)
                        self.assertIn('gateforge_http_request_duration_seconds_count{service="demo"} 2', scrape.text)
                    self.assertEqual(len(upstream_peers), 2)
                    self.assertEqual(upstream_peers[0], upstream_peers[1])
                    backend, = app.state.backend_pools["demo"].backends
                    self.assertEqual((backend.request_attempts, backend.tcp_connections_opened), (2, 1))
                    self.assertFalse(pooled_client.is_closed)
            self.assertTrue(pooled_client.is_closed)

    async def test_real_upstreams_route_around_a_stopped_instance_and_recover_after_restart(self):
        def origin(name):
            app = FastAPI()

            @app.get("/ready")
            async def ready():
                return {"status": "ready"}

            @app.get("/echo")
            async def echo():
                return {"instance": name}

            return app

        first_app, second_app = origin("first"), origin("second")
        api_key, record = make_key(services=("demo",))
        async with serve_locally(second_app) as second, AsyncExitStack() as first_server:
            first = await first_server.enter_async_context(serve_locally(first_app))
            app = create_app({"demo": {
                "instances": [first, second],
                "health_check": {"path": "/ready", "interval": 1, "timeout": 0.3,
                                 "failure_threshold": 1, "recovery_threshold": 1},
            }}, api_keys=[record], rate_limit=UNLIMITED)
            async with serve_locally(app) as gateway, httpx.AsyncClient(
                base_url=gateway, trust_env=False, headers={"X-API-Key": api_key},
            ) as client:
                backend, spare = app.state.backend_pools["demo"].backends
                self.assertEqual([(await client.get("/proxy/demo/echo")).json()["instance"] for _ in range(2)],
                                 ["first", "second"])
                await first_server.aclose()
                response = await client.get("/proxy/demo/echo")
                self.assertEqual(response.json(), {"instance": "second"})
                self.assertFalse(backend.healthy)
                # Either the next foreground request or a concurrent health check observes the stop first.
                self.assertIn(backend.request_attempts, (1, 2))
                attempts_before = backend.request_attempts
                self.assertEqual(spare.request_attempts, 2)
                self.assertEqual((await client.get("/proxy/demo/echo")).json(), {"instance": "second"})
                self.assertEqual(backend.request_attempts, attempts_before)

                await first_server.enter_async_context(serve_locally(first_app, port=httpx.URL(first).port))
                async with asyncio.timeout(4):
                    while not backend.healthy:
                        await asyncio.sleep(0.01)
                self.assertEqual((await client.get("/proxy/demo/echo")).json(), {"instance": "first"})
