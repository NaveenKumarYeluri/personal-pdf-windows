"""Opt-in local stdio MCP (Model Context Protocol) server — offline, zero telemetry, zero Qt."""

from __future__ import annotations

import json
import math
import sys

from app.core.automation import execute_tool, list_tools

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "personal-pdf-suite", "version": "1.0.0"}


def _ok(req_id, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _err(req_id, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def handle_request(message: dict) -> dict | None:
    """Process one JSON-RPC 2.0 MCP request dict and return response dict (or None for notifications)."""
    if not isinstance(message, dict):
        return _err(None, -32600, "Invalid Request")
    if "jsonrpc" in message and message.get("jsonrpc") != "2.0":
        return _err(None, -32600, "Invalid Request: jsonrpc must be '2.0'")
    method = message.get("method")
    req_id = message.get("id")
    if req_id is not None and (
        isinstance(req_id, bool)
        or not isinstance(req_id, (str, int, float))
        or (isinstance(req_id, float) and not math.isfinite(req_id))
    ):
        return _err(None, -32600, "Invalid Request: invalid id type")
    if not isinstance(method, str) or not method.strip():
        return _err(req_id, -32600, "Invalid Request: method must be a non-empty string")
    params = message.get("params") if isinstance(message.get("params"), dict) else {}

    # Notifications have no id and produce no response
    if req_id is None and isinstance(method, str) and method.startswith("notifications/"):
        return None

    if method == "initialize":
        return _ok(
            req_id,
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
            },
        )
    if method == "ping":
        return _ok(req_id, {})
    if method == "tools/list":
        return _ok(req_id, {"tools": list_tools()})
    if method == "resources/list":
        return _ok(req_id, {"resources": []})
    if method == "prompts/list":
        return _ok(req_id, {"prompts": []})
    if method == "tools/call":
        tool_name = params.get("name")
        arguments = params.get("arguments")
        try:
            payload = execute_tool(tool_name, arguments)  # type: ignore[arg-type]
        except (KeyError, ValueError) as exc:
            return _ok(
                req_id,
                {
                    "isError": True,
                    "content": [{"type": "text", "text": str(exc)}],
                },
            )
        except Exception as exc:
            return _ok(
                req_id,
                {
                    "isError": True,
                    "content": [{"type": "text", "text": f"Tool execution error: {exc}"}],
                },
            )
        return _ok(
            req_id,
            {
                "isError": False,
                "content": [{"type": "text", "text": json.dumps(payload, indent=2)}],
            },
        )
    return _err(req_id, -32601, f"Method not found: {method!r}")


def serve_stdio() -> int:
    """Run line-delimited JSON-RPC 2.0 MCP loop on stdin/stdout."""
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            resp = _err(None, -32700, "Parse error")
        else:
            resp = handle_request(msg)
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(serve_stdio())
