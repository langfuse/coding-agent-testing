"""Harbor agent: Ask AI, the assistant on langfuse.com that answers from the Langfuse docs.

    agents: [{import_path: "ask_ai_agent:AskAiAgent"}]   (harbor_plugins/ on PYTHONPATH)

Ask AI is hosted by Inkeep and has an OpenAI-compatible chat completions API. Like Halo, it
does not run in the trial's sandbox: this agent sends the task's instruction as one user
message from the machine that runs Harbor and takes the reply as the final answer.

Two ways to ask, picked by ASK_AI_SITE_URL:

  Inkeep's API (default)   the model named by the job, no system prompt: Ask AI's raw material
  the docs site's route    POST <site>/api/chat, the route the chat on langfuse.com calls. The site
                           picks the model and adds its answer rules, so this is what a visitor
                           gets. No page context is sent: the chat sends the page the visitor is
                           on, and a question typed anywhere is the harder case.

What a trial leaves in the agent logs (uploaded to the sandbox too, where the verifier's
copy comes from):

  trajectory.json   the question and the answer as an ATIF trajectory, for the Langfuse results plugin
  ask-ai.txt        the final answer as one ``{"type": "result"}`` line, as the verifiers read it
  ask-ai.json       model, seconds, tokens (when the API reports them) and the links the answer cites

Environment:
  INKEEP_API_KEY    the Ask AI integration's API key. Without it a placeholder is sent, for a
                    proxy that adds the real key on the way out.
  INKEEP_BASE_URL   default https://api.inkeep.com/v1
  ASK_AI_MODEL      default inkeep-qa-expert; the job's model name (after the last "/") wins
  ASK_AI_SITE_URL   ask through this docs site's chat route instead, e.g. https://langfuse.com
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from harbor.agents.base import BaseAgent
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext

DEFAULT_BASE_URL = "https://api.inkeep.com/v1"
DEFAULT_MODEL = "inkeep-qa-expert"
PLACEHOLDER_KEY = "placeholder"
# Through the docs site the site picks the model; this only labels the results.
SITE_MODEL = "docs-site"
RETRY_STATUS = {408, 429, 500, 502, 503, 504, 529}
LINK = re.compile(r"https?://[^\s)\]>\"']+")


class AskAiError(RuntimeError):
    pass


def ask(question: str, *, model: str = DEFAULT_MODEL, base_url: str | None = None, key: str | None = None,
        attempts: int = 4, sleep=None) -> dict:
    """One question to Ask AI. Returns {"answer", "summary", "trajectory"}; raises AskAiError when it gives no answer."""
    sleep = sleep or time.sleep
    base = (base_url or os.environ.get("INKEEP_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
    headers = {"content-type": "application/json",
               "authorization": f"Bearer {key or os.environ.get('INKEEP_API_KEY') or PLACEHOLDER_KEY}"}
    body = json.dumps({"model": model, "messages": [{"role": "user", "content": question}], "stream": False}).encode()
    started = time.monotonic()
    last: Exception | None = None
    data = None
    for attempt in range(attempts):
        try:
            request = urllib.request.Request(base + "/chat/completions", data=body, headers=headers, method="POST")
            with urllib.request.urlopen(request, timeout=300) as response:
                data = json.load(response)
            break
        except urllib.error.HTTPError as error:
            last = error
            if error.code not in RETRY_STATUS:
                raise AskAiError(f"Ask AI call failed: HTTP {error.code}: {error.read()[:300]!r}") from error
        except (urllib.error.URLError, TimeoutError, ValueError) as error:
            last = error
        sleep(5 * (attempt + 1))
    if data is None:
        raise AskAiError(f"Ask AI call failed after {attempts} attempts: {last}")
    choice = (data.get("choices") or [{}])[0]
    answer = ((choice.get("message") or {}).get("content") or "").strip()
    usage = data.get("usage") or {}
    conversation_id = str(data.get("id") or uuid.uuid4().hex)
    summary = {
        "status": "SUCCEEDED" if answer else "EMPTY", "seconds": round(time.monotonic() - started, 1),
        "conversation_id": conversation_id, "host": base, "model": data.get("model") or model,
        "finish_reason": choice.get("finish_reason"),
        "input_tokens": usage.get("prompt_tokens"), "output_tokens": usage.get("completion_tokens"),
        "links": sorted(set(LINK.findall(answer))),
    }
    final = {"total_steps": 2}
    if usage:
        final.update(total_prompt_tokens=usage.get("prompt_tokens"), total_completion_tokens=usage.get("completion_tokens"))
    trajectory = {
        "schema_version": "ATIF-v1.8", "session_id": conversation_id,
        "agent": {"name": "ask-ai", "version": "unknown", "model_name": summary["model"]},
        "steps": [{"step_id": 1, "source": "user", "message": question},
                  {"step_id": 2, "source": "agent", "message": answer, "model_name": summary["model"]}],
        "final_metrics": final,
        "extra": {key: summary[key] for key in ("conversation_id", "status", "seconds", "host")},
    }
    return {"answer": answer, "summary": summary, "trajectory": trajectory}


def read_ui_stream(raw: str) -> tuple[str, str | None]:
    """(answer text, error) from an AI SDK UI message stream: server-sent ``data: {...}`` events."""
    text, error = [], None
    for line in raw.splitlines():
        if not line.startswith("data:"):
            continue
        try:
            event = json.loads(line[5:].strip())
        except ValueError:
            continue  # "[DONE]"
        if not isinstance(event, dict):
            continue
        if event.get("type") == "text-delta":
            text.append(event.get("delta") or "")
        elif event.get("type") == "error":
            error = str(event.get("errorText") or event)
    return "".join(text).strip(), error


def ask_site(question: str, *, site: str, attempts: int = 4, sleep=None) -> dict:
    """One question through a docs site's chat route. Same result shape as ask()."""
    sleep = sleep or time.sleep
    base = site.rstrip("/")
    body = json.dumps({"messages": [{"id": uuid.uuid4().hex, "role": "user",
                                     "parts": [{"type": "text", "text": question}]}]}).encode()
    headers = {"content-type": "application/json", "user-agent": "agent-testing/ask-ai"}
    started = time.monotonic()
    last: Exception | str | None = None
    answer = ""
    for attempt in range(attempts):
        try:
            request = urllib.request.Request(base + "/api/chat", data=body, headers=headers, method="POST")
            with urllib.request.urlopen(request, timeout=300) as response:
                answer, error = read_ui_stream(response.read().decode(errors="replace"))
            if answer and not error:
                break
            # An upstream failure arrives inside the stream, sometimes after part of an answer.
            answer, last = "", error or "empty answer"
        except urllib.error.HTTPError as error:
            last = error
            if error.code not in RETRY_STATUS:
                raise AskAiError(f"Ask AI call to {base} failed: HTTP {error.code}: {error.read()[:300]!r}") from error
        except (urllib.error.URLError, TimeoutError) as error:
            last = error
        sleep(5 * (attempt + 1))
    if not answer:
        raise AskAiError(f"Ask AI at {base} gave no answer after {attempts} attempts: {last}")
    conversation_id = uuid.uuid4().hex
    summary = {"status": "SUCCEEDED", "seconds": round(time.monotonic() - started, 1), "conversation_id": conversation_id,
               "host": base, "model": SITE_MODEL, "finish_reason": None, "input_tokens": None, "output_tokens": None,
               "links": sorted(set(LINK.findall(answer)))}
    trajectory = {
        "schema_version": "ATIF-v1.8", "session_id": conversation_id,
        "agent": {"name": "ask-ai", "version": "unknown", "model_name": SITE_MODEL},
        "steps": [{"step_id": 1, "source": "user", "message": question},
                  {"step_id": 2, "source": "agent", "message": answer, "model_name": SITE_MODEL}],
        "final_metrics": {"total_steps": 2},
        "extra": {key: summary[key] for key in ("conversation_id", "status", "seconds", "host")},
    }
    return {"answer": answer, "summary": summary, "trajectory": trajectory}


class AskAiAgent(BaseAgent):
    @staticmethod
    def name() -> str:
        return "ask-ai"

    def version(self) -> str | None:
        return None

    async def setup(self, environment: BaseEnvironment) -> None:
        pass

    async def run(self, instruction: str, environment: BaseEnvironment, context: AgentContext) -> None:
        model = (self.model_name or os.environ.get("ASK_AI_MODEL") or DEFAULT_MODEL).split("/")[-1]
        site = os.environ.get("ASK_AI_SITE_URL")
        if site:
            result = await asyncio.to_thread(ask_site, instruction, site=site)
        else:
            result = await asyncio.to_thread(ask, instruction, model=model)
        summary = result["summary"]
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        files = {
            "trajectory.json": json.dumps(result["trajectory"], indent=2),
            "ask-ai.json": json.dumps(summary, indent=2),
            "ask-ai.txt": json.dumps({"type": "result", "result": result["answer"]}) + "\n",
        }
        # The verifier reads the sandbox's copy of the agent logs, so they go there as well.
        await environment.exec(f"mkdir -p {self.environment_logs_dir}")
        for name, text in files.items():
            (self.logs_dir / name).write_text(text)
            await environment.upload_file(self.logs_dir / name, f"{self.environment_logs_dir}/{name}")
        if not result["answer"]:
            raise AskAiError("Ask AI returned an empty answer")

    def populate_context_post_run(self, context: AgentContext) -> None:
        path = Path(self.logs_dir) / "ask-ai.json"
        if not path.exists():
            return
        summary = json.loads(path.read_text())
        context.n_input_tokens = summary.get("input_tokens")
        context.n_output_tokens = summary.get("output_tokens")
