from fastapi import FastAPI, Request

app = FastAPI()

@app.api_route("/echo", methods=["GET", "POST"])
async def echo(request: Request):
    return {"method": request.method, "query": list(request.query_params.multi_items()),
            "body": (await request.body()).decode("utf-8", errors="replace")}
