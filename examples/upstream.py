import itertools
import os

from fastapi import FastAPI, Request, Response

app = FastAPI()
# Counts echo replies, so a repeated number shows the gateway answered from its cache.
sequence = itertools.count(1)


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.api_route("/echo", methods=["GET", "POST"])
async def echo(request: Request, response: Response):
    if instance := os.getenv("GATEFORGE_DEMO_INSTANCE"):
        response.headers["X-Demo-Instance"] = instance
    response.headers["X-Demo-Sequence"] = str(next(sequence))
    return {"method": request.method, "query": list(request.query_params.multi_items()),
            "body": (await request.body()).decode("utf-8", errors="replace")}


@app.get("/flaky")
async def flaky(response: Response):
    """Instance "a" fails here while its health check passes, for circuit breaker demos."""
    instance = os.getenv("GATEFORGE_DEMO_INSTANCE", "")
    response.headers["X-Demo-Instance"] = instance
    if instance == "a":
        response.status_code = 503
    return {"instance": instance}
