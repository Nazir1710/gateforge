import os

from fastapi import FastAPI, Request, Response

app = FastAPI()


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.api_route("/echo", methods=["GET", "POST"])
async def echo(request: Request, response: Response):
    if instance := os.getenv("GATEFORGE_DEMO_INSTANCE"):
        response.headers["X-Demo-Instance"] = instance
    return {"method": request.method, "query": list(request.query_params.multi_items()),
            "body": (await request.body()).decode("utf-8", errors="replace")}
