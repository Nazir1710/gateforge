import asyncio
import socket
import unittest
from contextlib import asynccontextmanager
from unittest.mock import patch

import httpx
import uvicorn
from support import make_key

from examples.upstream import app as demo_app
from gateforge.main import create_app


@asynccontextmanager
async def serve_locally(app):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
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
            await demo_app(scope, receive, send)

        async with serve_locally(sample) as upstream:
            api_key, record = make_key(services=("demo",))
            app = create_app({"demo": upstream}, api_keys=[record])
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
                        empty_query = await client.get("/proxy/demo/echo")
                        self.assertEqual(empty_query.json()["query"], [])
                    self.assertEqual(len(upstream_peers), 2)
                    self.assertEqual(upstream_peers[0], upstream_peers[1])
                    self.assertFalse(pooled_client.is_closed)
            self.assertTrue(pooled_client.is_closed)
