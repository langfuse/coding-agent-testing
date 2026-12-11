import base64
import hashlib
import json

import pytest
import skill_sources


def test_langfuse_specs_select_label_or_version():
    assert skill_sources.parse_langfuse("langfuse:langfuse") == ("langfuse", {})
    assert skill_sources.parse_langfuse("langfuse:langfuse@staging") == ("langfuse", {"label": "staging"})
    assert skill_sources.parse_langfuse("langfuse:langfuse@v3") == ("langfuse", {"version": "3"})
    assert skill_sources.parse_langfuse("langfuse:langfuse@7") == ("langfuse", {"version": "7"})
    with pytest.raises(ValueError):
        skill_sources.parse_langfuse("langfuse:../etc")


def _file(path, content):
    digest = base64.b64encode(hashlib.sha256(content.encode()).digest()).decode()
    return {"path": path, "content": content, "sha256Hash": digest}


def test_fetch_writes_the_version_and_checks_hashes(tmp_path, monkeypatch):
    body = {"version": 3, "labels": ["latest"], "projectId": "p", "commitMessage": "m",
            "files": [_file("SKILL.md", "---\nname: langfuse\n---\n"), _file("references/cli.md", "cli")]}
    seen = {}

    def fake_get(base, auth, path, **params):
        seen.update(path=path, params=params)
        return body

    monkeypatch.setattr(skill_sources, "_get", fake_get)
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk")
    skill = skill_sources.fetch_langfuse("langfuse:langfuse@latest", tmp_path)
    assert skill.tag == "managed/langfuse@v3" and skill.source == str(tmp_path / "langfuse-v3/langfuse")
    assert (tmp_path / "langfuse-v3/langfuse/references/cli.md").read_text() == "cli"
    assert seen == {"path": "/api/public/skills/langfuse", "params": {"includeContent": "true", "label": "latest"}}
    assert json.loads((tmp_path / "langfuse-v3/skill.json").read_text())["version"] == 3

    body["files"][1]["sha256Hash"] = "tampered"
    with pytest.raises(RuntimeError, match="sha256"):
        skill_sources.fetch_langfuse("langfuse:langfuse@latest", tmp_path)
    body["files"] = [_file("../escape.md", "x"), _file("SKILL.md", "x")]
    with pytest.raises(ValueError, match="unsafe"):
        skill_sources.fetch_langfuse("langfuse:langfuse", tmp_path)


def test_git_and_local_sources_pass_through(tmp_path):
    (tmp_path / "my-skill").mkdir()
    (tmp_path / "my-skill/SKILL.md").write_text("---\nname: my-skill\n---\n")
    assert skill_sources.resolve("langfuse/skills@abc123").source == "langfuse/skills@abc123"
    local = skill_sources.resolve(str(tmp_path / "my-skill"))
    assert local.tag == "local/my-skill"
    assert skill_sources.tag_slug("managed/langfuse@v3") == "managed-langfuse-v3"


def test_an_organization_key_names_the_skills_project(monkeypatch):
    for var in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "SKILLS_LANGFUSE_PROJECT_ID",
                "RESULTS_LANGFUSE_PROJECT_ID", "LANGFUSE_PROJECT_ID", "RESULTS_LANGFUSE_PUBLIC_KEY",
                "RESULTS_LANGFUSE_SECRET_KEY"):
        monkeypatch.delenv(var, raising=False)
    assert skill_sources.project_id() == "cmq89cdm501bvad0d3ffeadia"  # no key: the proxy's org key, results project
    monkeypatch.setenv("RESULTS_LANGFUSE_PROJECT_ID", "none")  # results off: skills keep their project
    assert skill_sources.project_id() == "cmq89cdm501bvad0d3ffeadia"
    monkeypatch.setenv("RESULTS_LANGFUSE_PROJECT_ID", "proj-results")
    assert skill_sources.project_id() == "proj-results"
    monkeypatch.setenv("SKILLS_LANGFUSE_PROJECT_ID", "proj-skills")
    assert skill_sources.project_id() == "proj-skills"
    assert skill_sources._credentials()[1].startswith("Basic ")  # placeholder keys for the proxy
