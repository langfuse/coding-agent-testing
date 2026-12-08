"""What a verifier can read about a finished trial, and how it reports results.

Verifiers run in their own container after the agent's container has stopped.
Harbor copies in the agent's workspace (``/app``) and logs (``/logs/agent``) as
artifacts. Results go to ``/logs/verifier``:

  reward.json   numeric metrics only (Harbor's reward format)
  details.json  everything else: ``categorical`` metrics, a ``comment`` and evidence

The scores plugin writes both to Langfuse as scores on the trial's session.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

AGENT_LOGS = Path(os.environ.get("CHECK_AGENT_LOGS", "/logs/agent"))
WORKSPACE = Path(os.environ.get("CHECK_WORKSPACE", "/app"))
OUT = Path(os.environ.get("CHECK_OUT", "/logs/verifier"))
TESTS = Path(os.environ.get("CHECK_TESTS", "/tests"))
SKIP_DIRS = {"node_modules", ".venv", "venv", ".git", "__pycache__", ".next", "dist", "build", ".mypy_cache"}
SKIP_FILES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "uv.lock", "poetry.lock"}
MAX_BYTES = 2_000_000


def expected() -> dict:
    """The catalog item's expectations, written into tests/ by the build script."""
    return json.loads((TESTS / "expected.json").read_text())


def text_files(root: Path):
    if not root.exists():
        return
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        if path.is_file() and not path.is_symlink() and path.stat().st_size <= MAX_BYTES:
            try:
                yield path, path.read_text(errors="ignore")
            except OSError:
                continue


def final_answer() -> str | None:
    """Last result text from Claude Code / Cursor stream-json or Codex JSONL logs."""
    answer = None
    for path, text in text_files(AGENT_LOGS):
        if path.suffix not in {".txt", ".jsonl", ".log"} or "sessions" in path.parts:
            continue
        for line in text.splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            if event.get("type") == "result" and isinstance(event.get("result"), str):
                answer = event["result"]  # Claude Code, Cursor
            item = event.get("item") or {}
            if event.get("type") == "item.completed" and item.get("type") == "agent_message":
                answer = item.get("text") or answer  # Codex
    return answer


def tool_calls() -> list[tuple[str, str]]:
    """(tool name, input as text) for every tool call in the agent logs.

    Claude Code stream-json tool_use blocks, Codex command executions and MCP
    calls, and Cursor tool_call events. Inputs only: what the agent asked for,
    not what came back.
    """
    calls: list[tuple[str, str]] = []
    for path, text in text_files(AGENT_LOGS):
        if path.suffix not in {".txt", ".jsonl", ".log"} or "sessions" in path.parts:
            continue
        for line in text.splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            if event.get("type") == "assistant":
                for part in (event.get("message") or {}).get("content") or []:
                    if isinstance(part, dict) and part.get("type") == "tool_use":
                        calls.append((str(part.get("name", "")), json.dumps(part.get("input") or {})))
            item = event.get("item") or {}
            if event.get("type") == "item.completed" and item.get("type") == "command_execution":
                calls.append(("shell", str(item.get("command", ""))))
            if event.get("type") == "item.completed" and item.get("type") == "mcp_tool_call":
                calls.append((f"mcp__{item.get('server', '')}__{item.get('tool', '')}", json.dumps(item.get("arguments"))))
            if event.get("type") == "tool_call" and event.get("subtype") == "started":
                for key, call in (event.get("tool_call") or {}).items():
                    if isinstance(call, dict):
                        calls.append((key, json.dumps(call.get("args") or {})))
    return calls


def agent_session_id() -> str | None:
    """The agent's own session id (Claude Code), from its logs."""
    for path, text in text_files(AGENT_LOGS):
        if path.suffix != ".txt":
            continue
        m = re.search(r'"session_id"\s*:\s*"([0-9a-f-]{36})"', text)
        if m:
            return m.group(1)
    return None


def workspace_changes() -> dict[str, str]:
    """Files the agent added or changed in /app, compared with the fixture as built."""
    manifest_path = TESTS / "fixture_manifest.json"
    original = json.loads(manifest_path.read_text()) if manifest_path.exists() else {}
    changed = {}
    for path, text in text_files(WORKSPACE):
        rel = str(path.relative_to(WORKSPACE))
        if path.name in SKIP_FILES:
            continue
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if original.get(rel) != digest:
            changed[rel] = text
    return changed


def write_results(reward: dict[str, float | int], details: dict) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "reward.json").write_text(json.dumps(reward))
    (OUT / "details.json").write_text(json.dumps(details, indent=2, ensure_ascii=False))
    print(json.dumps(reward))
