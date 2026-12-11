"""Real local Meko MCP JSON-RPC client and runtime helper.

Talks exclusively to an official local Meko instance over loopback HTTP (`/mcp`).
Never prints or logs the bearer token. Fails closed with `MekoConnectionError`
when Meko is unreachable, returns a protocol/tool error, or fails SHA-256 verification.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .models import canonical_json_bytes

DEFAULT_PORT = 7791
DEFAULT_DATAPACK_NAME = "exception-replay-ops"


class MekoError(RuntimeError):
    """Base exception for Meko MCP client failures."""


class MekoConnectionError(MekoError):
    """Raised when local Meko cannot be reached or returns transport/tool failure."""


class MekoIntegrityError(MekoError):
    """Raised when an artifact retrieved from Meko fails SHA-256 verification."""


def project_root() -> Path:
    return Path(__file__).resolve().parent.parent.parent


def find_meko_binary() -> Path:
    env_bin = os.environ.get("MEKO_BIN")
    if env_bin and Path(env_bin).is_file():
        return Path(env_bin)
    runtime_dir = project_root() / ".meko-runtime"
    if runtime_dir.is_dir():
        for candidate in sorted(runtime_dir.glob("meko-*/bin/meko"), reverse=True):
            if candidate.is_file():
                return candidate
    on_path = shutil.which("meko")
    if on_path:
        return Path(on_path)
    raise MekoConnectionError(
        "Official local Meko binary not found in .meko-runtime/ or PATH. "
        "Download the official release into .meko-runtime/ or set MEKO_BIN."
    )


def default_data_dir() -> Path:
    env_dir = os.environ.get("MEKO_DATA_DIR")
    if env_dir:
        return Path(env_dir)
    return project_root() / ".meko-data"


def get_meko_status(data_dir: Path | None = None) -> dict[str, Any]:
    meko_bin = find_meko_binary()
    dd = data_dir or default_data_dir()
    try:
        out = subprocess.check_output(
            [str(meko_bin), "status", "--json", "--data-dir", str(dd)],
            text=True,
            stderr=subprocess.PIPE,
            timeout=10,
        )
        return json.loads(out)
    except Exception as exc:
        raise MekoConnectionError(f"Meko status check failed for {dd}: {exc}") from exc


def ensure_meko_running(data_dir: Path | None = None, port: int = DEFAULT_PORT) -> dict[str, Any]:
    meko_bin = find_meko_binary()
    dd = data_dir or default_data_dir()
    dd.mkdir(parents=True, exist_ok=True)
    try:
        st = get_meko_status(dd)
        if st.get("running") and (st.get("context_engine") or {}).get("state") == "ready":
            return st
    except MekoConnectionError:
        pass
    try:
        subprocess.check_output(
            [str(meko_bin), "start", "--data-dir", str(dd), "--port", str(port)],
            text=True,
            stderr=subprocess.STDOUT,
            timeout=60,
        )
    except subprocess.CalledProcessError as exc:
        raise MekoConnectionError(f"Failed to start local Meko: {exc.output}") from exc
    return get_meko_status(dd)


def restart_meko(data_dir: Path | None = None, port: int = DEFAULT_PORT) -> dict[str, Any]:
    meko_bin = find_meko_binary()
    dd = data_dir or default_data_dir()
    try:
        subprocess.run(
            [str(meko_bin), "stop", "--data-dir", str(dd)],
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=20,
        )
        subprocess.check_output(
            [str(meko_bin), "start", "--data-dir", str(dd), "--port", str(port)],
            text=True,
            stderr=subprocess.STDOUT,
            timeout=60,
        )
    except Exception as exc:
        raise MekoConnectionError(f"Failed to restart local Meko: {exc}") from exc
    return get_meko_status(dd)


def stop_meko(data_dir: Path | None = None) -> None:
    meko_bin = find_meko_binary()
    dd = data_dir or default_data_dir()
    subprocess.run(
        [str(meko_bin), "stop", "--data-dir", str(dd)],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=20,
    )


def resolve_connection(
    mcp_url: str | None = None,
    data_dir: Path | None = None,
    token: str | None = None,
) -> tuple[str, str]:
    dd = data_dir or default_data_dir()
    if mcp_url and token is not None:
        return mcp_url, token
    meko_bin = find_meko_binary()
    try:
        raw = subprocess.check_output(
            [str(meko_bin), "token", "--json", "--data-dir", str(dd)],
            text=True,
            stderr=subprocess.PIPE,
            timeout=10,
        )
        info = json.loads(raw)
    except Exception as exc:
        raise MekoConnectionError(f"Unable to read Meko local connection info: {exc}") from exc
    resolved_url = mcp_url or info.get("url") or f"http://127.0.0.1:{DEFAULT_PORT}/mcp"
    resolved_token = token if token is not None else str(info.get("token") or "")
    if not resolved_url:
        raise MekoConnectionError("Meko MCP URL could not be resolved.")
    return resolved_url, resolved_token


class MekoMCPClient:
    """Independent MCP session client for a single agent or operator request."""

    def __init__(
        self,
        client_name: str,
        mcp_url: str | None = None,
        data_dir: Path | None = None,
        token: str | None = None,
        timeout: float = 20.0,
    ) -> None:
        self.client_name = client_name
        self.timeout = timeout
        self.mcp_url, self._token = resolve_connection(
            mcp_url=mcp_url, data_dir=data_dir, token=token
        )
        self.session_id: str | None = None
        self._req_id = 0
        self.server_info: dict[str, Any] = {}
        self.initialized = False

    def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(self.mcp_url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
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
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "ignore")[:300]
            raise MekoConnectionError(
                f"Meko MCP HTTP {exc.code} on {self.mcp_url}: {detail}"
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise MekoConnectionError(
                f"Meko MCP unreachable at {self.mcp_url}: {exc}"
            ) from exc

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
        if "error" in res:
            raise MekoConnectionError(f"Meko initialize error: {res['error']}")
        self.server_info = (res.get("result") or {}).get("serverInfo") or {}
        try:
            self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        except MekoConnectionError:
            pass
        self.initialized = True
        return self.server_info

    def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        if not self.initialized:
            self.initialize()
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
            raise MekoConnectionError(f"MCP JSON-RPC error on {name}: {res['error']}")
        result = res.get("result") or {}
        if result.get("isError"):
            raise MekoConnectionError(f"MCP tool error on {name}: {result}")
        content = result.get("content") or []
        if content and isinstance(content, list) and content[0].get("type") == "text":
            txt = content[0].get("text", "")
            try:
                parsed = json.loads(txt)
            except json.JSONDecodeError:
                return {"raw_text": txt}
            if isinstance(parsed, dict) and parsed.get("error"):
                raise MekoConnectionError(
                    f"Meko tool {name} returned error={parsed.get('error')}: {parsed.get('detail')}"
                )
            return parsed
        return result

    def ensure_datapack(
        self,
        datapack_name: str = DEFAULT_DATAPACK_NAME,
        bootstrap_agent_id: str = "datapack-bootstrap",
    ) -> str:
        """Create or find the named isolated datapack using Meko's required bootstrap conversation."""
        boot = self.call_tool(
            "conversation_create",
            {
                "agent_id": bootstrap_agent_id,
                "session_id": f"bootstrap-{bootstrap_agent_id}-{datapack_name}",
                "title": f"Datapack bootstrap: {datapack_name}",
                "metadata": {"record_type": "bootstrap", "target_datapack": datapack_name},
            },
        )
        boot_cid = boot.get("conversation_id") or boot.get("id")
        existing = self.call_tool("datapack_list", {"conversation_id": boot_cid})
        rows = existing if isinstance(existing, list) else existing.get("datapacks", [])
        for row in rows:
            if isinstance(row, dict) and (
                row.get("datapack_name") == datapack_name or row.get("name") == datapack_name
            ):
                return str(row.get("datapack_id") or row.get("id"))
        created = self.call_tool(
            "datapack_create",
            {"conversation_id": boot_cid, "name": datapack_name},
        )
        dp_id = created.get("datapack_id") or created.get("id")
        if not dp_id:
            raise MekoConnectionError(f"Unexpected datapack_create response: {created}")
        return str(dp_id)

    def delete_datapack_if_exists(
        self,
        datapack_name: str = DEFAULT_DATAPACK_NAME,
        bootstrap_agent_id: str = "datapack-bootstrap",
    ) -> bool:
        boot = self.call_tool(
            "conversation_create",
            {
                "agent_id": bootstrap_agent_id,
                "session_id": f"bootstrap-{bootstrap_agent_id}-{datapack_name}",
                "title": f"Datapack bootstrap: {datapack_name}",
            },
        )
        boot_cid = boot.get("conversation_id") or boot.get("id")
        existing = self.call_tool("datapack_list", {"conversation_id": boot_cid})
        rows = existing if isinstance(existing, list) else existing.get("datapacks", [])
        for row in rows:
            if isinstance(row, dict) and (
                row.get("datapack_name") == datapack_name or row.get("name") == datapack_name
            ):
                dp_id = str(row.get("datapack_id") or row.get("id"))
                self.call_tool(
                    "datapack_delete",
                    {"conversation_id": boot_cid, "datapack_id": dp_id},
                )
                return True
        return False

    def create_conversation(
        self,
        *,
        datapack_id: str,
        agent_id: str,
        session_id: str,
        title: str,
        metadata: dict[str, Any] | None = None,
        run_id: str | None = None,
    ) -> str:
        args: dict[str, Any] = {
            "datapack_id": datapack_id,
            "agent_id": agent_id,
            "session_id": session_id,
            "title": title,
        }
        if metadata is not None:
            args["metadata"] = metadata
        if run_id is not None:
            args["run_id"] = run_id
        res = self.call_tool("conversation_create", args)
        cid = res.get("conversation_id") or res.get("id")
        if not cid:
            raise MekoConnectionError(f"conversation_create missing id: {res}")
        return str(cid)

    def update_conversation_metadata(
        self,
        *,
        datapack_id: str,
        conversation_id: str,
        agent_id: str,
        metadata: dict[str, Any],
        title: str | None = None,
    ) -> dict[str, Any]:
        args: dict[str, Any] = {
            "datapack_id": datapack_id,
            "conversation_id": conversation_id,
            "agent_id": agent_id,
            "metadata": metadata,
        }
        if title is not None:
            args["title"] = title
        return self.call_tool("conversation_update", args)

    def add_message(
        self,
        *,
        datapack_id: str,
        conversation_id: str,
        agent_id: str,
        input_text: str,
        output_text: str,
        reasoning: str = "",
        plan: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        seed: str | None = None,
    ) -> dict[str, Any]:
        args: dict[str, Any] = {
            "datapack_id": datapack_id,
            "conversation_id": conversation_id,
            "agent_id": agent_id,
            "input": input_text,
            "output": output_text,
        }
        if reasoning:
            args["reasoning"] = reasoning
        if plan:
            args["plan"] = plan
        if metadata:
            args["metadata"] = metadata
        if seed:
            args["seed"] = seed
        return self.call_tool("conversation_add_message", args)

    def list_all_conversations(
        self,
        *,
        datapack_id: str,
        conversation_id: str,
        agent_id: str,
        page_size: int = 100,
    ) -> list[dict[str, Any]]:
        all_rows: list[dict[str, Any]] = []
        offset = 0
        while True:
            res = self.call_tool(
                "conversation_list",
                {
                    "datapack_id": datapack_id,
                    "conversation_id": conversation_id,
                    "agent_id": agent_id,
                    "limit": page_size,
                    "offset": offset,
                },
            )
            batch = res.get("conversations") or []
            all_rows.extend(batch)
            if not res.get("has_more") or not batch:
                break
            offset += len(batch)
        return all_rows

    def get_conversation_with_messages(
        self,
        *,
        datapack_id: str,
        conversation_id: str,
        owner_agent_id: str,
        limit: int = 50,
    ) -> dict[str, Any]:
        return self.call_tool(
            "conversation_get",
            {
                "datapack_id": datapack_id,
                "conversation_id": conversation_id,
                "agent_id": owner_agent_id,
                "include_messages": True,
                "limit": limit,
            },
        )

    def artifact_put_json(
        self,
        *,
        datapack_id: str,
        conversation_id: str,
        agent_id: str,
        filename: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        raw_bytes = canonical_json_bytes(payload)
        expected_sha = hashlib.sha256(raw_bytes).hexdigest()
        res = self.call_tool(
            "artifact_put",
            {
                "datapack_id": datapack_id,
                "conversation_id": conversation_id,
                "agent_id": agent_id,
                "filename": filename,
                "content_type": "application/json",
                "content_base64": base64.b64encode(raw_bytes).decode("ascii"),
            },
        )
        returned_sha = res.get("content_hash")
        if returned_sha != expected_sha:
            raise MekoIntegrityError(
                f"artifact_put SHA-256 mismatch for {filename}: expected={expected_sha}, got={returned_sha}"
            )
        return res

    def artifact_put_text(
        self,
        *,
        datapack_id: str,
        conversation_id: str,
        agent_id: str,
        filename: str,
        text: str,
        content_type: str = "text/markdown",
    ) -> dict[str, Any]:
        raw_bytes = text.encode("utf-8")
        expected_sha = hashlib.sha256(raw_bytes).hexdigest()
        res = self.call_tool(
            "artifact_put",
            {
                "datapack_id": datapack_id,
                "conversation_id": conversation_id,
                "agent_id": agent_id,
                "filename": filename,
                "content_type": content_type,
                "content_base64": base64.b64encode(raw_bytes).decode("ascii"),
            },
        )
        if res.get("content_hash") != expected_sha:
            raise MekoIntegrityError(f"artifact_put text SHA-256 mismatch for {filename}")
        return res

    def artifact_get_json(
        self,
        *,
        datapack_id: str,
        conversation_id: str,
        agent_id: str,
        content_hash: str,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        res = self.call_tool(
            "artifact_get",
            {
                "datapack_id": datapack_id,
                "conversation_id": conversation_id,
                "agent_id": agent_id,
                "content_hash": content_hash,
            },
        )
        b64 = res.get("content_base64")
        if not b64:
            raise MekoIntegrityError(f"artifact_get returned no inline bytes for {content_hash}")
        raw_bytes = base64.b64decode(b64)
        actual_sha = hashlib.sha256(raw_bytes).hexdigest()
        if actual_sha != content_hash:
            raise MekoIntegrityError(
                f"SHA-256 integrity check failed for artifact {content_hash}: actual={actual_sha}"
            )
        return json.loads(raw_bytes.decode("utf-8")), res

    def artifact_get_text(
        self,
        *,
        datapack_id: str,
        conversation_id: str,
        agent_id: str,
        content_hash: str,
    ) -> tuple[str, dict[str, Any]]:
        res = self.call_tool(
            "artifact_get",
            {
                "datapack_id": datapack_id,
                "conversation_id": conversation_id,
                "agent_id": agent_id,
                "content_hash": content_hash,
            },
        )
        b64 = res.get("content_base64")
        if not b64:
            raise MekoIntegrityError(f"artifact_get returned no inline bytes for {content_hash}")
        raw_bytes = base64.b64decode(b64)
        actual_sha = hashlib.sha256(raw_bytes).hexdigest()
        if actual_sha != content_hash:
            raise MekoIntegrityError(f"SHA-256 integrity check failed for text artifact {content_hash}")
        return raw_bytes.decode("utf-8"), res

    def memory_add(
        self,
        *,
        datapack_id: str,
        conversation_id: str,
        agent_id: str,
        text: str,
        metadata: dict[str, Any] | None = None,
        run_id: str | None = None,
    ) -> tuple[str, dict[str, Any]]:
        args: dict[str, Any] = {
            "datapack_id": datapack_id,
            "conversation_id": conversation_id,
            "agent_id": agent_id,
            "text": text,
        }
        if metadata:
            args["metadata"] = metadata
        if run_id:
            args["run_id"] = run_id
        res = self.call_tool("memory_add", args)
        results = res.get("results") or []
        mem_id = (
            (results[0].get("id") if results and isinstance(results[0], dict) else None)
            or res.get("memory_id")
            or res.get("id")
        )
        if not mem_id:
            raise MekoConnectionError(f"memory_add did not return a memory id: {res}")
        return str(mem_id), res

    def memory_promote(
        self,
        *,
        datapack_id: str,
        conversation_id: str,
        agent_id: str,
        memory_ids: list[str],
    ) -> dict[str, Any]:
        return self.call_tool(
            "memory_promote",
            {
                "datapack_id": datapack_id,
                "conversation_id": conversation_id,
                "agent_id": agent_id,
                "memory_ids": memory_ids,
            },
        )

    def memory_search(
        self,
        *,
        datapack_id: str,
        conversation_id: str,
        agent_id: str,
        query: str,
        limit: int = 15,
    ) -> list[dict[str, Any]]:
        res = self.call_tool(
            "memory_search",
            {
                "datapack_id": datapack_id,
                "conversation_id": conversation_id,
                "agent_id": agent_id,
                "query": query,
                "limit": limit,
            },
        )
        return list(res.get("results") or [])

    def memory_get_by_id(
        self,
        *,
        datapack_id: str,
        conversation_id: str,
        agent_id: str,
        memory_id: str,
    ) -> dict[str, Any]:
        return self.call_tool(
            "memory_get_by_id",
            {
                "datapack_id": datapack_id,
                "conversation_id": conversation_id,
                "agent_id": agent_id,
                "memory_id": memory_id,
            },
        )

    def context_search(
        self,
        *,
        datapack_id: str,
        conversation_id: str,
        agent_id: str,
        query: str,
        limit: int = 10,
    ) -> dict[str, Any]:
        return self.call_tool(
            "context_search",
            {
                "datapack_id": datapack_id,
                "conversation_id": conversation_id,
                "agent_id": agent_id,
                "query": query,
                "limit": limit,
            },
        )

    def upload_knowledge_file(
        self,
        *,
        datapack_id: str,
        conversation_id: str,
        agent_id: str,
        file_path: Path,
        wait_seconds: float = 15.0,
    ) -> dict[str, Any]:
        up = self.call_tool(
            "knowledgebase_upload_file",
            {
                "datapack_id": datapack_id,
                "conversation_id": conversation_id,
                "agent_id": agent_id,
                "path": str(file_path.resolve()),
            },
        )
        doc_key = up.get("document_key")
        if not doc_key or up.get("state") == "completed" or up.get("already_uploaded"):
            return up
        deadline = time.time() + wait_seconds
        last_status = up
        while time.time() < deadline:
            st = self.call_tool(
                "knowledgebase_document_status",
                {
                    "datapack_id": datapack_id,
                    "conversation_id": conversation_id,
                    "agent_id": agent_id,
                    "document_key": doc_key,
                },
            )
            last_status = st
            if st.get("state") in ("completed", "failed", "abandoned", "oversized"):
                break
            time.sleep(0.25)
        return {**up, "final_status": last_status}

    def knowledgebase_search(
        self,
        *,
        datapack_id: str,
        conversation_id: str,
        agent_id: str,
        query: str,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        res = self.call_tool(
            "knowledgebase_search",
            {
                "datapack_id": datapack_id,
                "conversation_id": conversation_id,
                "agent_id": agent_id,
                "query": query,
                "limit": limit,
            },
        )
        return list(res.get("results") or [])
