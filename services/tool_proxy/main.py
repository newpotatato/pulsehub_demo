"""Minimal Tool Proxy stub for local development.

In production this would be a full proxy that routes MCP tool calls
to deploy-service. For local testing it just responds OK to everything
so the rest of the stack can start.
"""
from fastapi import FastAPI, Request
import httpx
import os

app = FastAPI(title="Tool Proxy (stub)")

DEPLOY_SERVICE_URL = os.environ.get("PULSE_DEPLOY_SERVICE_URL", "http://deploy-service:8090")


@app.get("/health")
def health():
    return {"status": "ok", "mode": "stub"}


@app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
async def proxy(path: str, request: Request):
    """Forward everything to deploy-service."""
    body = await request.body()
    async with httpx.AsyncClient(timeout=300) as client:
        r = await client.request(
            method=request.method,
            url=f"{DEPLOY_SERVICE_URL}/{path}",
            content=body,
            headers={k: v for k, v in request.headers.items()
                     if k.lower() not in ("host", "content-length")},
            params=dict(request.query_params),
        )
    from fastapi.responses import Response
    return Response(content=r.content, status_code=r.status_code,
                    media_type=r.headers.get("content-type", "application/json"))
