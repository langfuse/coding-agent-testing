"""Resolve a --skill source for a Harbor job.

    langfuse:<name>              Langfuse skill management, version labeled production
    langfuse:<name>@<label>      the version that carries <label> (e.g. staging, exp-a)
    langfuse:<name>@v<N>         version N
    <org>/<repo>[@<ref>]         a GitHub repo (Harbor reads skills/*/SKILL.md), e.g. langfuse/skills@<sha>
    ./path/to/skill              a local folder with SKILL.md

Langfuse-managed skills are downloaded to build/skills/<name>-v<N>/<name>/ and passed
to Harbor as a local folder. Credentials for the project that holds the skill:
LANGFUSE_PUBLIC_KEY / _SECRET_KEY / _BASE_URL (without them: placeholder keys for a proxy that adds
the organization key), and SKILLS_LANGFUSE_PROJECT_ID for an organization key.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
SKILLS_DIR = ROOT / "build/skills"
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


@dataclass(frozen=True)
class Skill:
    source: str  # what Harbor gets: a local path or a git source
    tag: str     # short label for job names and trace metadata, e.g. managed/langfuse@v3
    info: dict   # provenance written next to the job config


PLACEHOLDER_KEYS = ("pk-lf-placeholder", "sk-lf-placeholder")


def _credentials() -> tuple[str, str]:
    pk, sk = os.environ.get("LANGFUSE_PUBLIC_KEY"), os.environ.get("LANGFUSE_SECRET_KEY")
    base = (os.environ.get("LANGFUSE_BASE_URL") or "https://cloud.langfuse.com").rstrip("/")
    if not (pk and sk):
        pk, sk = PLACEHOLDER_KEYS  # a proxy adds the organization key on the way out
    return base, "Basic " + base64.b64encode(f"{pk}:{sk}".encode()).decode()


def project_id() -> str | None:
    """Project holding the skills, for an organization key: SKILLS_LANGFUSE_PROJECT_ID, else the
    results project (RESULTS_LANGFUSE_PROJECT_ID, or code-agent-testing without a key here)."""
    if value := os.environ.get("SKILLS_LANGFUSE_PROJECT_ID", "").strip():
        return value
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "harbor_plugins"))
    import agent_testing_langfuse as plugin

    # RESULTS_LANGFUSE_PROJECT_ID=none turns results off, not the skills project.
    if not plugin.results_off() and (value := plugin._explicit_project_id()):
        return value
    return None if plugin._has_keys() else plugin.DEFAULT_RESULTS_PROJECT_ID


def _get(base: str, auth: str, path: str, **params) -> dict:
    url = base + path + ("?" + urllib.parse.urlencode(params) if params else "")
    headers = {"Authorization": auth}
    if project := project_id():
        headers["langfuse-project-id"] = project
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"GET {path}: HTTP {exc.code} {exc.read()[:300]!r}") from exc


def parse_langfuse(spec: str) -> tuple[str, dict[str, str]]:
    """'langfuse:name@label' -> ('name', {'label': 'label'}); '@v3' -> {'version': '3'}."""
    name, _, selector = spec.removeprefix("langfuse:").partition("@")
    if not NAME.match(name):
        raise ValueError(f"invalid skill name {name!r}")
    if not selector:
        return name, {}
    if re.fullmatch(r"v?\d+", selector):
        return name, {"version": selector.lstrip("v")}
    return name, {"label": selector}


def _safe_relpath(path: str) -> PurePosixPath:
    rel = PurePosixPath(path)
    if rel.is_absolute() or ".." in rel.parts or not rel.parts:
        raise ValueError(f"unsafe file path in skill: {path!r}")
    return rel


def fetch_langfuse(spec: str, out_root: Path = SKILLS_DIR) -> Skill:
    name, selector = parse_langfuse(spec)
    base, auth = _credentials()
    data = _get(base, auth, f"/api/public/skills/{urllib.parse.quote(name)}", includeContent="true", **selector)
    version = data["version"]
    target = out_root / f"{name}-v{version}" / name
    shutil.rmtree(target.parent, ignore_errors=True)
    files = data.get("files") or []
    if not any(f["path"] == "SKILL.md" for f in files):
        raise RuntimeError(f"skill {name} v{version} has no SKILL.md")
    for f in files:
        content = f.get("content")
        if content is None:
            raise RuntimeError(f"skill {name} v{version}: {f['path']} came back without content")
        raw = content.encode()
        digest = base64.b64encode(hashlib.sha256(raw).digest()).decode()
        if f.get("sha256Hash") and f["sha256Hash"] != digest:
            raise RuntimeError(f"skill {name} v{version}: {f['path']} does not match its sha256 hash")
        dest = target / _safe_relpath(f["path"])
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw)
    info = {"kind": "langfuse", "name": name, "version": version, "labels": data.get("labels") or [],
            "requested": selector or {"label": "production"}, "commit_message": data.get("commitMessage"),
            "project_id": data.get("projectId"), "files": sorted(f["path"] for f in files)}
    (target.parent / "skill.json").write_text(json.dumps(info, indent=1))
    return Skill(source=str(target), tag=f"managed/{name}@v{version}", info=info)


def resolve(spec: str) -> Skill:
    if spec.startswith("langfuse:"):
        return fetch_langfuse(spec)
    if spec.startswith((".", "/", "~")):
        path = Path(spec).expanduser().resolve()
        if not (path / "SKILL.md").exists() and not any(path.glob("*/SKILL.md")):
            raise FileNotFoundError(f"no SKILL.md in {path} or its subfolders")
        return Skill(source=str(path), tag=f"local/{path.name}", info={"kind": "local", "path": str(path)})
    return Skill(source=spec, tag=spec, info={"kind": "git", "source": spec})


def tag_slug(tag: str) -> str:
    """A job-name-safe version of a skill tag: managed/langfuse@v3 -> managed-langfuse-v3."""
    return re.sub(r"[^a-z0-9]+", "-", tag.lower()).strip("-")
