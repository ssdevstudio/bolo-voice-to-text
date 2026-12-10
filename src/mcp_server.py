"""Minimal read-only MCP server over stdio (Hex's ``hex mcp``): serves the
meetings Bolo recorded on this machine. No network, no API key, no app
needed — it reads the local meeting files directly.

Tools: list_meetings, search_transcripts, get_transcript, get_meeting_notes,
get_chapters. Resources: ``bolo-meeting://<meeting_id>`` (Markdown).
"""
from __future__ import annotations

import json
import sys
from typing import Any

from . import config, meeting_store

PROTOCOL = "2025-06-18"

TOOLS = [
    {"name": "list_meetings", "description": "Recorded meetings, newest first.",
     "inputSchema": {"type": "object", "properties": {"limit": {"type": "integer", "default": 20}}}},
    {"name": "search_transcripts",
     "description": "Stemmed, typo-tolerant, BM25-ranked search over meeting transcripts and notes.",
     "inputSchema": {"type": "object", "required": ["query"], "properties": {
         "query": {"type": "string"}, "limit": {"type": "integer", "default": 10}}}},
    {"name": "get_transcript",
     "description": "A meeting as You/Them turns, optionally one time range (seconds) or one speaker.",
     "inputSchema": {"type": "object", "required": ["meeting_id"], "properties": {
         "meeting_id": {"type": "string"}, "start": {"type": "number"}, "end": {"type": "number"},
         "speaker": {"type": "string", "enum": ["You", "Them"]}}}},
    {"name": "get_meeting_notes", "description": "Stored title and summary, when there is one.",
     "inputSchema": {"type": "object", "required": ["meeting_id"],
                     "properties": {"meeting_id": {"type": "string"}}}},
    {"name": "get_chapters", "description": "Topics a meeting moved through, when it has chapters.",
     "inputSchema": {"type": "object", "required": ["meeting_id"],
                     "properties": {"meeting_id": {"type": "string"}}}},
]


def _text(obj: Any) -> dict[str, Any]:
    s = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False, indent=2)
    return {"content": [{"type": "text", "text": s}]}


def _meeting(args: dict[str, Any]) -> dict[str, Any]:
    m = meeting_store.load(str(args.get("meeting_id", "")))
    if not m:
        raise ValueError(f"no meeting {args.get('meeting_id')!r}")
    return m


def call_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    if name == "list_meetings":
        rows = [meeting_store.summary_row(m) for m in meeting_store.list_meetings()]
        return _text(rows[: int(args.get("limit", 20))])
    if name == "search_transcripts":
        return _text(meeting_store.search(str(args.get("query", "")), int(args.get("limit", 10))))
    if name == "get_transcript":
        m = _meeting(args)
        return _text(meeting_store.transcript_text(
            m, start=args.get("start"), end=args.get("end"), speaker=args.get("speaker")) or "(empty)")
    if name == "get_meeting_notes":
        notes = _meeting(args).get("notes") or {}
        return _text({"title": notes.get("title"), "summary": notes.get("summary")}
                     if notes.get("summary") else "This meeting has no notes.")
    if name == "get_chapters":
        ch = (_meeting(args).get("notes") or {}).get("chapters") or []
        return _text(ch or "This meeting has no chapters.")
    raise ValueError(f"unknown tool {name}")


def handle(req: dict[str, Any]) -> dict[str, Any] | None:
    mid, method, params = req.get("id"), req.get("method", ""), req.get("params") or {}
    if mid is None:  # notification
        return None
    try:
        if method == "initialize":
            result: Any = {"protocolVersion": params.get("protocolVersion", PROTOCOL),
                           "capabilities": {"tools": {}, "resources": {}},
                           "serverInfo": {"name": "bolo", "version": config.VERSION}}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call":
            try:
                result = call_tool(params.get("name", ""), params.get("arguments") or {})
            except Exception as e:
                result = {"content": [{"type": "text", "text": str(e)}], "isError": True}
        elif method == "resources/list":
            result = {"resources": [{"uri": f"bolo-meeting://{m['id']}", "name": meeting_store.title_of(m),
                                     "mimeType": "text/markdown"} for m in meeting_store.list_meetings()]}
        elif method == "resources/read":
            uri = params.get("uri", "")
            m = meeting_store.load(uri.removeprefix("bolo-meeting://"))
            if not m:
                raise ValueError(f"unknown resource {uri}")
            result = {"contents": [{"uri": uri, "mimeType": "text/markdown",
                                    "text": meeting_store.to_markdown(m)}]}
        else:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"no method {method}"}}
        return {"jsonrpc": "2.0", "id": mid, "result": result}
    except Exception as e:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": str(e)}}


def serve(stdin: Any = None, stdout: Any = None) -> None:
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError:
            resp: dict[str, Any] | None = {"jsonrpc": "2.0", "id": None,
                                           "error": {"code": -32700, "message": "parse error"}}
        else:
            resp = handle(req) if isinstance(req, dict) else None
        if resp is not None:
            stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            stdout.flush()
