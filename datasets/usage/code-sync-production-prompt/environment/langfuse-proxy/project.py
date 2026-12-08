"""Throwaway Langfuse projects for usage trials, created with an organization key.

Only projects whose name starts with ``PROJECT_PREFIX`` are ever deleted, and
``delete`` is called with ids this module created. The organization key
(LANGFUSE_ORG_*) lives in this sidecar only; the agent never sees it or the
project's own keys.
"""

from __future__ import annotations

import datetime as dt
import os
import re
import secrets
import time
from dataclasses import dataclass

import httpx

PROJECT_PREFIX = "langfuse_usage-"
MAX_NAME = 60  # Langfuse rejects longer project names


def _org_client() -> httpx.Client:
    return httpx.Client(
        base_url=os.environ.get("LANGFUSE_ORG_BASE_URL", "https://cloud.langfuse.com"),
        auth=(os.environ["LANGFUSE_ORG_PUBLIC_KEY"], os.environ["LANGFUSE_ORG_SECRET_KEY"]),
        timeout=60,
    )


@dataclass(frozen=True)
class SandboxProject:
    id: str
    name: str
    base_url: str
    public_key: str
    secret_key: str

    def client(self) -> httpx.Client:
        return httpx.Client(base_url=self.base_url, auth=(self.public_key, self.secret_key), timeout=60)

    def agent_env(self) -> dict[str, str]:
        return {"LANGFUSE_PUBLIC_KEY": self.public_key, "LANGFUSE_SECRET_KEY": self.secret_key,
                "LANGFUSE_BASE_URL": self.base_url}


def project_name(label: str) -> str:
    suffix = f"-{secrets.token_hex(3)}"
    slug = re.sub(r"[^a-z0-9-]+", "-", label.lower()).strip("-")[: MAX_NAME - len(PROJECT_PREFIX) - len(suffix)]
    return f"{PROJECT_PREFIX}{slug.rstrip('-')}{suffix}"


def create(label: str) -> SandboxProject:
    name = project_name(label)
    with _org_client() as c:
        r = c.post("/api/public/projects", json={"name": name, "retention": 0})
        r.raise_for_status()
        pid = r.json()["id"]
        project = SandboxProject(pid, name, str(c.base_url).rstrip("/"), "", "")
        # A just-created project can briefly 404 on its key endpoint.
        for attempt in range(6):
            k = c.post(f"/api/public/projects/{pid}/apiKeys", json={"note": "agent-testing usage trial"})
            if k.status_code < 300:
                key = k.json()
                return SandboxProject(pid, name, project.base_url, key["publicKey"], key["secretKey"])
            time.sleep(2 * (attempt + 1))
    delete(project)
    k.raise_for_status()
    raise RuntimeError("could not create a project API key")


def delete(project: SandboxProject) -> None:
    if not project.name.startswith(PROJECT_PREFIX):
        raise ValueError("refusing to delete a project the usage harness did not create")
    with _org_client() as c:
        for attempt in range(5):
            r = c.delete(f"/api/public/projects/{project.id}")
            if r.status_code in (200, 202, 204, 404):
                return
            time.sleep(2 * (attempt + 1))
        r.raise_for_status()


def cleanup_stale(max_age_hours: float = 6.0) -> list[str]:
    """Delete leftover usage projects (e.g. from a killed container)."""
    cutoff = dt.datetime.now(dt.UTC) - dt.timedelta(hours=max_age_hours)
    removed = []
    with _org_client() as c:
        r = c.get("/api/public/organizations/projects")
        r.raise_for_status()
        for p in r.json().get("projects", []):
            created = dt.datetime.fromisoformat(p["createdAt"])
            if p["name"].startswith(PROJECT_PREFIX) and created < cutoff:
                c.delete(f"/api/public/projects/{p['id']}")
                removed.append(p["name"])
    return removed
