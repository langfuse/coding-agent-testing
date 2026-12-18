"""Autonomous repository migration runner executing all file steps in one trace."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import anthropic
from langfuse import get_client, observe, propagate_attributes

client = anthropic.Anthropic()


@observe(name="read_source_file", as_type="tool")
def read_source_file(repo_root: Path, rel_path: str) -> dict[str, Any]:
    target = repo_root / rel_path
    content = target.read_text(encoding="utf-8")
    return {"path": rel_path, "char_len": len(content), "content": content}


@observe(name="apply_codemod_patch", as_type="tool")
def apply_codemod_patch(repo_root: Path, rel_path: str, updated_source: str) -> dict[str, Any]:
    target = repo_root / rel_path
    target.write_text(updated_source, encoding="utf-8")
    return {"path": rel_path, "written_chars": len(updated_source)}


@observe(name="run_pytest_suite", as_type="tool")
def run_pytest_suite(repo_root: Path) -> dict[str, Any]:
    proc = subprocess.run(
        ["pytest", "-vv", "--tb=long"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    return {"returncode": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr}


@observe(name="claude-migration-turn", as_type="generation")
def call_migration_model(messages: list[dict[str, Any]]) -> dict[str, Any]:
    langfuse = get_client()
    resp = client.messages.create(
        model="claude-sonnet-4-5",
        max_tokens=4096,
        system=(
            "You are an autonomous Python v1-to-v2 migration agent. Inspect each full file, "
            "rewrite deprecated APIs, and verify the full pytest output before finishing."
        ),
        messages=messages,
    )
    reply_text = "".join(block.text for block in resp.content if block.type == "text")
    langfuse.update_current_generation(
        model="claude-sonnet-4-5",
        input=messages,
        output={"role": "assistant", "content": reply_text},
        usage_details={"input": resp.usage.input_tokens, "output": resp.usage.output_tokens},
    )
    return {"role": "assistant", "content": reply_text}


@observe(name="repo-migrator", as_type="agent")
def migrate_repository(job_id: str, repo_root: Path, target_files: list[str]) -> dict[str, Any]:
    # Single top-level trace covering every file read, patch, and full test log in the batch.
    with propagate_attributes(session_id=job_id, metadata={"file_count": str(len(target_files))}):
        transcript: list[dict[str, Any]] = []
        migrated = 0
        for rel_path in target_files:
            file_payload = read_source_file(repo_root, rel_path)
            step_messages = [
                *transcript,
                {
                    "role": "user",
                    "content": f"Migrate `{rel_path}`:\n\n```python\n{file_payload['content']}\n```",
                },
            ]
            assistant_turn = call_migration_model(step_messages)
            apply_codemod_patch(repo_root, rel_path, assistant_turn["content"])
            test_run = run_pytest_suite(repo_root)
            transcript.extend(
                [
                    step_messages[-1],
                    assistant_turn,
                    {"role": "user", "content": f"Pytest output after `{rel_path}`:\n{test_run['stdout']}"},
                ]
            )
            migrated += 1
    get_client().flush()
    return {"job_id": job_id, "migrated_files": migrated}
