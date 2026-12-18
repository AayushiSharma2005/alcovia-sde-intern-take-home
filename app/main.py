"""HTTP service exposing the Alcovia assistant tool layer."""

from __future__ import annotations

import os
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
import uvicorn

from app.data_store import DataStore
from app.policy import ToolError, authenticate_caller
from app.tools import TOOL_HANDLERS, TOOL_SPECS


def create_app(store: DataStore | None = None) -> FastAPI:
    """Create the FastAPI application wired to a DataStore instance."""
    app = FastAPI(title="Alcovia Assistant Tool Layer", version="1.0.0")
    app.state.store = store or DataStore()

    @app.get("/tools")
    async def get_tools() -> list[dict[str, Any]]:
        return TOOL_SPECS

    @app.post("/reset")
    async def reset_state() -> dict[str, Any]:
        app.state.store.reset()
        return {"ok": True, "data": {"reset": True}}

    @app.post(
        "/tools/{tool_name}",
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {
                        "schema": {
                            "type": "object",
                            "required": ["caller_id", "role"],
                            "properties": {
                                "caller_id": {"type": "string", "example": "P001"},
                                "role": {
                                    "type": "string",
                                    "enum": ["teen", "parent", "coach"],
                                    "example": "parent",
                                },
                                "args": {
                                    "type": "object",
                                    "default": {},
                                    "example": {},
                                },
                            },
                        }
                    }
                },
            }
        },
    )
    async def call_tool(tool_name: str, request: Request) -> JSONResponse:
        handler = TOOL_HANDLERS.get(tool_name)
        if handler is None:
            return JSONResponse(
                content={
                    "ok": False,
                    "error": {
                        "code": "not_found",
                        "message": f"Unknown tool '{tool_name}'.",
                    },
                }
            )

        try:
            payload = await request.json()
        except Exception:
            return JSONResponse(
                content={
                    "ok": False,
                    "error": {
                        "code": "invalid_request",
                        "message": "Request body must be valid JSON.",
                    },
                }
            )

        if not isinstance(payload, dict):
            return JSONResponse(
                content={
                    "ok": False,
                    "error": {
                        "code": "invalid_request",
                        "message": "Request body must be a JSON object.",
                    },
                }
            )

        args = payload.get("args")
        if args is None:
            args = {}
        elif not isinstance(args, dict):
            return JSONResponse(
                content={
                    "ok": False,
                    "error": {
                        "code": "invalid_request",
                        "message": "'args' must be a JSON object.",
                    },
                }
            )

        try:
            caller = authenticate_caller(
                app.state.store,
                payload.get("caller_id"),
                payload.get("role"),
            )
            data = handler(app.state.store, caller, args)
            return JSONResponse(content={"ok": True, "data": data})
        except ToolError as exc:
            return JSONResponse(
                content={
                    "ok": False,
                    "error": {
                        "code": exc.code,
                        "message": exc.message,
                    },
                }
            )

    return app


app = create_app()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    uvicorn.run("app.main:app", host="0.0.0.0", port=port)
