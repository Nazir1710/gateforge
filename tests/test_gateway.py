import json
import unittest
import httpx
from fastapi.testclient import TestClient
from gateforge.main import create_app

class GatewayTests(unittest.TestCase):
    def setUp(self):
        def upstream(request):
            if request.url.path == "/timeout":
                raise httpx.ReadTimeout("test")
            if request.url.path == "/failure":
                raise httpx.ConnectError("test")
            return httpx.Response(201, stream=httpx.ByteStream(json.dumps({
                "url": str(request.url), "method": request.method,
                "body": request.content.decode(), "spoof": request.headers.get("x-forwarded-for"),
            }).encode()), headers={"Content-Type": "application/json", "Connection": "x-private", "x-private": "no", "x-demo": "yes"})
        self.client = TestClient(create_app({"demo": "http://example.test"}, httpx.MockTransport(upstream)))
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def test_health(self):
        self.assertEqual(self.client.get("/health").json()["status"], "ok")

    def test_forward(self):
        r = self.client.post("/proxy/demo/echo?x=1&x=2", content="hello",
                             headers={"X-Forwarded-For": "spoof"})
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.json(), {"url": "http://example.test/echo?x=1&x=2",
                                    "method": "POST", "body": "hello", "spoof": None})
        self.assertNotIn("x-private", r.headers)
        self.assertEqual(r.headers["x-demo"], "yes")

    def test_unknown_service(self):
        self.assertEqual(self.client.get("/proxy/nope/echo").status_code, 404)

    def test_timeout(self):
        self.assertEqual(self.client.get("/proxy/demo/timeout").status_code, 504)

    def test_failure(self):
        self.assertEqual(self.client.get("/proxy/demo/failure").status_code, 502)

    def test_encoded_traversal(self):
        self.assertEqual(self.client.get("/proxy/demo/%252e%252e/echo").status_code, 400)

    def test_limit(self):
        self.assertEqual(self.client.post("/proxy/demo/echo", content=b"a"*(2*1024*1024+1)).status_code, 413)

    def test_config(self):
        with self.assertRaises(ValueError):
            create_app({"demo": "file:///etc/passwd"})

if __name__ == "__main__":
    unittest.main()
