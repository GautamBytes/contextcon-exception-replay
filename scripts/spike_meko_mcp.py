#!/usr/bin/env python3
"""Real Meko Local OSS MCP Persistence Spike.

Proves on macOS with official local Meko binary, isolated --data-dir, and loopback:
1. Process 1 (MCP writer session) creates a datapack, writes a scoped synthetic
   supplier exception memory, stores an immutable SHA-256 artifact, and logs
   an attributable conversation trace.
2. Local Meko server is fully stopped and restarted.
3. Process 2 (separate MCP reader session) retrieves the exception via memory_search,
   memory_get_by_id, context_search, artifact_get, and conversation_list/get,
   proving persistence and attribution across restart and across distinct agent_ids.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
MEKO_BIN = ROOT / ".meko-runtime" / "meko-1.20261210.0" / "bin" / "meko"
DATA_DIR = ROOT / ".meko-data"
PORT = 7791
STATE_FILE = ROOT / ".meko-spike-state.json"


def get_meko_connection() -> tuple[str, str]:
    raw = subprocess.check_output(
        [str(MEKO_BIN), "token", "--json", "--data-dir", str(DATA_DIR)],
        text=True,
    )
    info = json.loads(raw)
    url = info.get("url") or f"http://127.0.0.1:{PORT}/mcp"
    token = info.get("token") or ""
    if not token:
        raise RuntimeError("Meko token missing; is Meko running?")
    return url, token


class MekoMCPClient:
    def __init__(self, client_name: str) -> None:
        self.url, self._token = get_meko_connection()
        self.client_name = client_name
        self.session_id: str | None = None
        self._req_id = 0

    def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {self._token}",
        }
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(self.url, data=data, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=30) as resp:
            sid = resp.headers.get("Mcp-Session-Id")
            if sid:
                self.session_id = sid
            ctype = resp.headers.get("Content-Type", "")
            raw = resp.read().decode("utf-8")
            if not raw.strip():
                return {}
            if "text/event-stream" in ctype:
                for line in raw.splitlines():
                    if line.startswith("data: "):
                        return json.loads(line[6:])
            return json.loads(raw)

    def initialize(self) -> dict[str, Any]:
        self._req_id += 1
        res = self._post(
            {
                "jsonrpc": "2.0",
                "id": self._req_id,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": self.client_name, "version": "0.1.0"},
                },
            }
        )
        try:
            self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        except urllib.error.HTTPError:
            pass
        return res

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        self._req_id += 1
        res = self._post(
            {
                "jsonrpc": "2.0",
                "id": self._req_id,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
        )
        if "error" in res:
            raise RuntimeError(f"MCP JSON-RPC error on {name}: {res['error']}")
        result = res.get("result", {})
        if result.get("isError"):
            raise RuntimeError(f"MCP tool error on {name}: {result}")
        # Parse standard MCP text content into JSON when possible
        content = result.get("content", [])
        if content and isinstance(content, list) and content[0].get("type") == "text":
            txt = content[0].get("text", "")
            try:
                return json.loads(txt)
            except json.JSONDecodeError:
                return {"raw_text": txt}
        return result


def run_writer() -> None:
    client = MekoMCPClient("exception-replay-spike-writer")
    init = client.initialize()
    server_info = init.get("result", {}).get("serverInfo", {})

    # Create or reuse spike datapack
    dp_name = "exception-replay-spike-dp"
    dp_list = client.call_tool("datapack_list", {})
    existing = None
    for dp in dp_list.get("datapacks", dp_list if isinstance(dp_list, list) else []):
        if isinstance(dp, dict) and dp.get("name") == dp_name:
            existing = dp
            break
    if existing:
        datapack_id = existing.get("id") or existing.get("datapack_id")
    else:
        dp_res = client.call_tool("datapack_create", {"name": dp_name})
        datapack_id = (
            dp_res.get("id")
            or dp_res.get("datapack_id")
            or (dp_res.get("datapack") or {}).get("id")
        )

    conv_res = client.call_tool(
        "conversation_create",
        {
            "agent_id": "supplier-policy-writer",
            "datapack_id": datapack_id,
            "session_id": "spike-writer-session-001",
            "title": "Spike: Seed Supplier Exception v1",
            "metadata": {"workflow": "exception-replay-spike", "role": "writer"},
        },
    )
    conv_id = conv_res.get("conversation_id") or conv_res.get("id")

    exception_payload = {
        "record_type": "supplier_exception_revision",
        "exception_id": "EXC-NB-402",
        "revision": 1,
        "status": "approved",
        "supplier_id": "SUP-NORTHBAY",
        "supplier_name": "NorthBay Precision Components",
        "sku": "BRG-4402-SEAL",
        "lot_scope": ["LOT-2026-Q4-A", "LOT-2026-Q4-B", "LOT-2026-Q4-C"],
        "action": "APPROVE_RETURN_NO_RESTOCK_FEE",
        "reason": "Confirmed seal elastomer cure defect across Q4 lots A-C",
        "approved_by": "ops-lead-dana",
        "approved_at": "2026-12-11T10:00:00Z",
    }

    canonical_bytes = json.dumps(exception_payload, sort_keys=True, indent=2).encode("utf-8")
    expected_sha = hashlib.sha256(canonical_bytes).hexdigest()

    art_res = client.call_tool(
        "artifact_put",
        {
            "filename": "EXC-NB-402-v1.json",
            "content_base64": base64.b64encode(canonical_bytes).decode("ascii"),
            "content_type": "application/json",
            "conversation_id": conv_id,
            "datapack_id": datapack_id,
            "agent_id": "supplier-policy-writer",
        },
    )

    memory_text = (
        "SUPPLIER_EXCEPTION EXC-NB-402 rev=1 | supplier=SUP-NORTHBAY (NorthBay Precision Components) "
        "| sku=BRG-4402-SEAL | lots=LOT-2026-Q4-A,LOT-2026-Q4-B,LOT-2026-Q4-C "
        "| action=APPROVE_RETURN_NO_RESTOCK_FEE | approved_by=ops-lead-dana "
        f"| artifact_sha256={expected_sha}"
    )
    mem_res = client.call_tool(
        "memory_add",
        {
            "text": memory_text,
            "conversation_id": conv_id,
            "datapack_id": datapack_id,
            "agent_id": "supplier-policy-writer",
            "metadata": {
                "record_type": "supplier_exception_revision",
                "exception_id": "EXC-NB-402",
                "revision": 1,
                "supplier_id": "SUP-NORTHBAY",
                "sku": "BRG-4402-SEAL",
                "artifact_sha256": expected_sha,
            },
        },
    )

    msg_res = client.call_tool(
        "conversation_add_message",
        {
            "conversation_id": conv_id,
            "datapack_id": datapack_id,
            "agent_id": "supplier-policy-writer",
            "input": "Record approved supplier exception EXC-NB-402 rev 1 for SUP-NORTHBAY BRG-4402-SEAL lots A-C.",
            "output": f"Stored immutable artifact {expected_sha} and memory record for EXC-NB-402 rev 1.",
            "reasoning": "Human ops lead Dana approved supplier RMA bulletin NB-2026-114.",
            "plan": ["artifact_put EXC-NB-402-v1.json", "memory_add EXC-NB-402 rev 1"],
            "metadata": {"exception_id": "EXC-NB-402", "revision": 1, "artifact_sha256": expected_sha},
            "seed": "spike-exc-nb-402-v1",
        },
    )

    state = {
        "server_info": server_info,
        "datapack_id": datapack_id,
        "writer_conversation_id": conv_id,
        "artifact_response": art_res,
        "expected_sha256": expected_sha,
        "memory_response": mem_res,
        "message_response": msg_res,
    }
    STATE_FILE.write_text(json.dumps(state, indent=2))
    print("WRITER_OK:", json.dumps(state, indent=2))


def run_reader() -> None:
    state = json.loads(STATE_FILE.read_text())
    datapack_id = state["datapack_id"]
    expected_sha = state["expected_sha256"]
    writer_conv_id = state["writer_conversation_id"]
    mem_res = state["memory_response"]
    memory_id = (
        mem_res.get("memory_id")
        or mem_res.get("id")
        or (mem_res.get("memory") or {}).get("id")
        or (mem_res.get("results", [{}])[0].get("id") if isinstance(mem_res.get("results"), list) and mem_res.get("results") else None)
    )
    art_hash = state["artifact_response"].get("content_hash") or expected_sha

    client = MekoMCPClient("exception-replay-spike-reader")
    init = client.initialize()

    reader_conv = client.call_tool(
        "conversation_create",
        {
            "agent_id": "returns-evaluator-agent",
            "datapack_id": datapack_id,
            "session_id": "spike-reader-session-002",
            "title": "Spike: Independent Reader Verification After Restart",
            "metadata": {"workflow": "exception-replay-spike", "role": "reader"},
        },
    )
    reader_conv_id = reader_conv.get("conversation_id") or reader_conv.get("id")

    search_res = client.call_tool(
        "memory_search",
        {
            "query": "SUP-NORTHBAY BRG-4402-SEAL LOT-2026-Q4-B return exception",
            "conversation_id": reader_conv_id,
            "datapack_id": datapack_id,
            "agent_id": "returns-evaluator-agent",
            "limit": 5,
        },
    )

    all_res = client.call_tool(
        "memory_get_all",
        {
            "conversation_id": reader_conv_id,
            "datapack_id": datapack_id,
            "agent_id": "returns-evaluator-agent",
        },
    )

    by_id_res = None
    if memory_id:
        by_id_res = client.call_tool(
            "memory_get_by_id",
            {
                "memory_id": memory_id,
                "conversation_id": reader_conv_id,
                "datapack_id": datapack_id,
                "agent_id": "returns-evaluator-agent",
            },
        )

    ctx_res = client.call_tool(
        "context_search",
        {
            "query": "EXC-NB-402 BRG-4402-SEAL",
            "conversation_id": reader_conv_id,
            "datapack_id": datapack_id,
            "agent_id": "returns-evaluator-agent",
            "limit": 5,
        },
    )

    art_get = client.call_tool(
        "artifact_get",
        {
            "content_hash": art_hash,
            "conversation_id": reader_conv_id,
            "datapack_id": datapack_id,
            "agent_id": "returns-evaluator-agent",
        },
    )

    conv_list = client.call_tool(
        "conversation_list",
        {
            "datapack_id": datapack_id,
            "conversation_id": reader_conv_id,
            "agent_id": "returns-evaluator-agent",
        },
    )

    # Test cross-agent conversation_get vs same-agent conversation_get
    conv_get_cross = None
    conv_get_cross_err = None
    try:
        conv_get_cross = client.call_tool(
            "conversation_get",
            {
                "conversation_id": writer_conv_id,
                "datapack_id": datapack_id,
                "agent_id": "returns-evaluator-agent",
                "include_messages": True,
            },
        )
    except Exception as exc:
        conv_get_cross_err = str(exc)

    conv_get_owner = client.call_tool(
        "conversation_get",
        {
            "conversation_id": writer_conv_id,
            "datapack_id": datapack_id,
            "agent_id": "supplier-policy-writer",
            "include_messages": True,
        },
    )

    # Test memory_promote behavior locally
    promote_res = None
    promote_err = None
    if memory_id:
        try:
            promote_res = client.call_tool(
                "memory_promote",
                {
                    "conversation_id": reader_conv_id,
                    "datapack_id": datapack_id,
                    "agent_id": "supplier-policy-writer",
                    "memory_ids": [memory_id],
                },
            )
        except Exception as exc:
            promote_err = str(exc)

    report = {
        "reader_server_info": init.get("result", {}).get("serverInfo", {}),
        "reader_conversation_id": reader_conv_id,
        "memory_id_resolved": memory_id,
        "memory_search": search_res,
        "memory_get_all": all_res,
        "memory_get_by_id": by_id_res,
        "context_search": ctx_res,
        "artifact_get": art_get,
        "conversation_list": conv_list,
        "conversation_get_cross_agent": conv_get_cross,
        "conversation_get_cross_agent_error": conv_get_cross_err,
        "conversation_get_owner_agent": conv_get_owner,
        "memory_promote": promote_res,
        "memory_promote_error": promote_err,
    }
    print("READER_OK:", json.dumps(report, indent=2))


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode == "writer":
        run_writer()
    elif mode == "reader":
        run_reader()
    else:
        print("Usage: spike_meko_mcp.py [writer|reader]", file=sys.stderr)
        sys.exit(2)
