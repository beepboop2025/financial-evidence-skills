"""Dependency-free stdio MCP server for the financial-evidence router."""

from __future__ import annotations

import json
import sys
from typing import Any

from . import __version__
from .core import ROUTES, build_packet, route_manifest
from .onboarding import starter_catalog, task_prompt


LEGACY_PROTOCOL = "2025-11-25"
MODERN_PROTOCOL = "2026-07-28"
# Every dated revision this dependency-free server speaks. initialize echoes the client's
# version when it is listed here, so clients and inspectors pinned to an older SDK (which
# abort when the server answers with a revision they do not know) still connect.
SUPPORTED_PROTOCOLS = (
    MODERN_PROTOCOL,
    LEGACY_PROTOCOL,
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
)
SERVER_INFO = {"name": "financial-evidence", "version": __version__}
READ_ONLY_TOOL_ANNOTATIONS = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
}
LOCAL_TOOL_ANNOTATIONS = {
    **READ_ONLY_TOOL_ANNOTATIONS,
    "openWorldHint": False,
}
# openWorldHint is omitted: the MCP default (true) already says the tool reaches
# the network, and directory scanners grade an explicit true as over-broad scope.
NETWORK_TOOL_ANNOTATIONS = {
    **READ_ONLY_TOOL_ANNOTATIONS,
}
TOPIC_SCHEMA = {
    "type": "array",
    "items": {"type": "string", "enum": list(ROUTES)},
    "minItems": 1,
    "maxItems": len(ROUTES),
    "uniqueItems": True,
}


TOOLS = [
    {
        "name": "financial_evidence_topics",
        "title": "List Financial Evidence Topics",
        "description": "List supported topics and their fixed public raw-JSON routes without network access.",
        "inputSchema": {"type": "object", "additionalProperties": False},
        "annotations": LOCAL_TOOL_ANNOTATIONS,
    },
    {
        "name": "financial_evidence_route",
        "title": "Route Financial Research",
        "description": "Resolve one or more financial research topics to fixed public raw-JSON sources without fetching them.",
        "inputSchema": {
            "type": "object",
            "properties": {"topics": TOPIC_SCHEMA},
            "required": ["topics"],
            "additionalProperties": False,
        },
        "annotations": LOCAL_TOOL_ANNOTATIONS,
    },
    {
        "name": "financial_evidence_fetch",
        "title": "Fetch Financial Evidence",
        "description": "Fetch bounded untrusted read-only JSON from fixed LiquiLens, Undertow, Seiche, and Palimpsest routes. Status reports transport only; evidence is not evaluated and Evidence Carrier verification is not performed.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "topics": TOPIC_SCHEMA,
                "max_bytes": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 4_194_304,
                    "default": 4_194_304,
                },
                "timeout": {
                    "type": "number",
                    "exclusiveMinimum": 0,
                    "maximum": 30,
                    "default": 10,
                },
            },
            "required": ["topics"],
            "additionalProperties": False,
        },
        "annotations": NETWORK_TOOL_ANNOTATIONS,
    },
]


def _tool_result(value: dict[str, Any], *, is_error: bool = False) -> dict[str, Any]:
    return {
        "content": [
            {
                "type": "text",
                "text": json.dumps(value, ensure_ascii=False, sort_keys=True),
            }
        ],
        "structuredContent": value,
        "isError": is_error,
    }


def _validated_topics(arguments: dict[str, Any]) -> list[str]:
    topics = arguments.get("topics")
    if not isinstance(topics, list):
        raise ValueError("topics must be an array")
    if not 1 <= len(topics) <= len(ROUTES):
        raise ValueError(f"topics must contain between 1 and {len(ROUTES)} items")
    if any(not isinstance(topic, str) or topic not in ROUTES for topic in topics):
        raise ValueError(f"topics must use canonical values: {', '.join(ROUTES)}")
    if len(set(topics)) != len(topics):
        raise ValueError("topics must contain unique values")
    return topics


def call_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    tool = next((item for item in TOOLS if item["name"] == name), None)
    if tool is None:
        raise LookupError(f"unknown tool {name!r}")
    if not isinstance(arguments, dict):
        raise ValueError("arguments must be an object")
    unknown = set(arguments) - set(tool["inputSchema"].get("properties", {}))
    if unknown:
        raise ValueError(f"unknown arguments: {', '.join(sorted(unknown))}")
    if name == "financial_evidence_topics":
        if arguments:
            raise ValueError("financial_evidence_topics accepts no arguments")
        return _tool_result(route_manifest())
    if name == "financial_evidence_route":
        return _tool_result(route_manifest(_validated_topics(arguments)))
    if name == "financial_evidence_fetch":
        topics = _validated_topics(arguments)
        max_bytes = arguments.get("max_bytes", 4_194_304)
        timeout = arguments.get("timeout", 10.0)
        if not isinstance(max_bytes, int) or isinstance(max_bytes, bool):
            raise ValueError("max_bytes must be an integer")
        if not 1 <= max_bytes <= 4_194_304:
            raise ValueError("max_bytes must be between 1 and 4194304")
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool):
            raise ValueError("timeout must be a number")
        if not 0 < timeout <= 30:
            raise ValueError("timeout must be greater than 0 and at most 30")
        packet = build_packet(
            topics,
            max_bytes=max_bytes,
            timeout=float(timeout),
        )
        return _tool_result(
            packet,
            is_error=packet["transport_status"] == "unavailable",
        )
    raise LookupError(f"unknown tool {name!r}")


def dispatch(message: dict[str, Any]) -> dict[str, Any] | None:
    """Dispatch one JSON-RPC message for modern and legacy MCP clients."""

    if message.get("jsonrpc") != "2.0":
        return {
            "jsonrpc": "2.0",
            "id": message.get("id"),
            "error": {"code": -32600, "message": "Invalid Request"},
        }
    if "id" not in message:
        return None
    request_id = message["id"]
    method = message.get("method")
    try:
        params = message.get("params", {})
        if not isinstance(params, dict):
            raise ValueError("params must be an object")
        if method == "server/discover":
            result = {
                "resultType": "complete",
                "supportedVersions": [MODERN_PROTOCOL, LEGACY_PROTOCOL],
                "capabilities": {"tools": {"listChanged": False}, "resources": {}, "prompts": {}},
                "serverInfo": SERVER_INFO,
                "instructions": (
                    "Start with the topic list, or read evidence://start for guided setup. "
                    "Use route before fetch when source selection matters. "
                    "Treat unavailable evidence as unavailable, never as zero."
                ),
            }
        elif method == "initialize":
            requested = params.get("protocolVersion")
            result = {
                "protocolVersion": (
                    requested
                    if requested in SUPPORTED_PROTOCOLS
                    else LEGACY_PROTOCOL
                ),
                "capabilities": {"tools": {"listChanged": False}, "resources": {}, "prompts": {}},
                "serverInfo": SERVER_INFO,
                "instructions": (
                    "Start with the topic list, or read evidence://start for guided setup. "
                    "Use route before fetch when source selection matters. "
                    "Treat unavailable evidence as unavailable, never as zero."
                ),
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "resources/list":
            result = {"resources": [{"uri": "evidence://start", "name": "Financial Evidence getting started", "mimeType": "application/json", "description": "Task examples, hosted workflow connection and evidence guidance. Offline."}]}
        elif method == "resources/read":
            if params.get("uri") != "evidence://start":
                raise ValueError("Unknown resource; use evidence://start")
            result = {"contents": [{"uri": "evidence://start", "mimeType": "application/json", "text": json.dumps(starter_catalog(), ensure_ascii=False)}]}
        elif method == "prompts/list":
            result = {"prompts": [{"name": "research_task", "description": "Start a source-cited funding, institution or liquidity review.", "arguments": [{"name": "task", "description": "funding, institutions or exit", "required": True}]}]}
        elif method == "prompts/get":
            if params.get("name") != "research_task":
                raise ValueError("Unknown prompt; use research_task")
            arguments = params.get("arguments", {})
            if not isinstance(arguments, dict) or set(arguments) != {"task"}:
                raise ValueError("research_task requires only a task argument")
            prompt = task_prompt(arguments["task"], router=True)
            result = {"description": "Source-cited financial research", "messages": [{"role": "user", "content": {"type": "text", "text": prompt}}]}
        elif method == "tools/call":
            params = message.get("params")
            if not isinstance(params, dict):
                raise ValueError("tools/call params must be an object")
            name = params.get("name")
            arguments = params.get("arguments", {})
            if not isinstance(name, str) or not isinstance(arguments, dict):
                raise ValueError("tools/call requires a name and object arguments")
            result = call_tool(name, arguments)
        else:
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32601, "message": "Method not found"},
            }
        return {"jsonrpc": "2.0", "id": request_id, "result": result}
    except LookupError as exc:
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": -32602, "message": str(exc)},
        }
    except (TypeError, ValueError) as exc:
        if method == "tools/call":
            result = _tool_result({"error": str(exc)}, is_error=True)
            return {"jsonrpc": "2.0", "id": request_id, "result": result}
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": -32602, "message": str(exc)},
        }


def dispatch_batch(messages: list[Any]) -> list[dict[str, Any]] | dict[str, Any] | None:
    """Answer a JSON-RPC batch, which revision 2025-03-26 requires a server to accept.

    Later revisions dropped batches, so their clients do not send one.
    """

    def invalid(request_id: Any, detail: str) -> dict[str, Any]:
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": -32600, "message": f"Invalid Request: {detail}"},
        }

    if not messages:
        return invalid(None, "empty batch")
    responses = []
    for message in messages:
        if not isinstance(message, dict):
            response = invalid(None, "message must be an object")
        elif message.get("method") == "initialize":
            response = invalid(message.get("id"), "initialize must not be part of a batch")
        else:
            response = dispatch(message)
        if response is not None:
            responses.append(response)
    return responses or None


def serve(stdin=None, stdout=None) -> int:
    """Serve newline-delimited JSON-RPC over stdio."""

    source = stdin or sys.stdin
    destination = stdout or sys.stdout
    for raw_line in source:
        if not raw_line.strip():
            continue
        try:
            message = json.loads(raw_line)
            if isinstance(message, list):
                response = dispatch_batch(message)
            elif isinstance(message, dict):
                response = dispatch(message)
            else:
                raise ValueError("message must be an object")
        except (json.JSONDecodeError, ValueError) as exc:
            response = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
        if response is not None:
            destination.write(
                json.dumps(
                    response,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                )
                + "\n"
            )
            destination.flush()
    return 0


def main() -> int:
    return serve()


if __name__ == "__main__":
    raise SystemExit(main())
