"""Deterministic loopback origin for the release benchmark."""

import os

from fastapi import FastAPI, Response

app = FastAPI()
payload = b"x" * int(os.environ.get("BENCHMARK_PAYLOAD_BYTES", "1024"))
instance = os.environ.get("BENCHMARK_INSTANCE", "a")


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/data")
async def data():
    return Response(payload, media_type="application/octet-stream",
                    headers={"X-Benchmark-Instance": instance, "Cache-Control": "max-age=120"})
