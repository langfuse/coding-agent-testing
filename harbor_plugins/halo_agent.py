"""Harbor agent: Halo, the Langfuse in-app assistant, driven the way the Langfuse UI drives it.

    agents: [{import_path: "halo_agent:HaloAgent"}]   (harbor_plugins/ on PYTHONPATH)

Halo has no public API and does not run in the trial's sandbox: it runs in the worker of a
Langfuse deployment, on that deployment's model, and reads the project through Langfuse's own
MCP tools. This agent therefore talks to the deployment from the machine that runs Harbor,
with the calls the UI makes: sign in with email and password, start a run on the project
with the task's instruction (tRPC ``inAppAgent.startRun``), poll the conversation until the
run ends and reject every tool approval, so Halo cannot write. The deployment needs
password sign-in without a captcha: a pull request preview or a local stack, not Langfuse
Cloud. Adapted from packages/mcp-bench in langfuse/langfuse (src/halo/runHalo.ts).

What a trial leaves in the agent logs (uploaded to the sandbox too, where the verifier's
copy comes from):

  trajectory.json   the conversation as an ATIF trajectory, for the Langfuse results plugin
  halo.txt          the final answer as one ``{"type": "result"}`` line, as the verifiers read it
  halo.json         run status, model, tool calls, tokens and cost

Tokens and cost come from the trace Halo writes of each run into the deployment's AI
features project (``<run id>-trace``), read with a key of that project. A cost the
deployment did not compute is estimated from the tokens (``cost_source``: trace, estimated,
partial when a model call has neither, or none).

Environment, set by run_suite.py:
  HALO_HOST, HALO_EMAIL, HALO_PASSWORD, HALO_PROJECT_ID
  HALO_TRACES_PUBLIC_KEY, HALO_TRACES_SECRET_KEY   optional: without them no tokens and cost
"""

from __future__ import annotations

import asyncio
import base64
import http.cookiejar
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

from harbor.agents.base import BaseAgent
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext

ENV = ("HALO_HOST", "HALO_EMAIL", "HALO_PASSWORD", "HALO_PROJECT_ID")
POLL_S = 1.5
# Langfuse fails a run after 15 minutes; cancel a little earlier and say so.
TIMEOUT_S = 14 * 60
TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED"}
# Halo's Langfuse MCP tools carry this prefix; its other tools (request context, skills,
# sandbox) are not MCP calls.
MCP_PREFIX = "langfuse_"

# USD per token, for a cost the deployment did not compute. From Langfuse's default model
# prices (worker/src/constants/default-model-prices.json in langfuse/langfuse).
PRICES = {
    "claude-opus-5-5": {"input": 4e-6, "output": 2e-5, "cache_write": 5e-6, "cache_read": 2e-7},
    "claude-sonnet-5-5": {"input": 2e-6, "output": 1e-5, "cache_write": 2.5e-6, "cache_read": 1e-7},
    # The usual small model, for the conversation title.
    "claude-haiku-5-5": {"input": 1e-7, "output": 5e-7, "cache_write": 1.25e-7, "cache_read": 1e-8},
}
# Amazon Bedrock adds 10% for a regional inference profile (eu., us., ...), none for global.
BEDROCK_REGIONAL = 1.1


class HaloError(RuntimeError):
    pass


class Session:
    """A signed-in Langfuse browser session: cookies and tRPC calls."""

    def __init__(self, host: str):
        self.host = host.rstrip("/")
        self._opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def request(self, path: str, body: dict | None = None, form: bool = False, headers: dict | None = None):
        data = None if body is None else (urllib.parse.urlencode(body) if form else json.dumps(body)).encode()
        headers = {**({} if body is None or form else {"content-type": "application/json"}), **(headers or {})}
        request = urllib.request.Request(self.host + path, data=data, headers=headers)
        try:
            with self._opener.open(request, timeout=60) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            try:
                return json.load(error)
            except ValueError:
                raise HaloError(f"{path}: HTTP {error.code}") from error

    def sign_in(self, email: str, password: str) -> None:
        csrf = self.request("/api/auth/csrf")["csrfToken"]
        self.request("/api/auth/callback/credentials", form=True,
                     body={"email": email, "password": password, "csrfToken": csrf, "json": "true"})
        if not (self.request("/api/auth/session") or {}).get("user"):
            raise HaloError(f"sign-in as {email} failed at {self.host}")

    def trpc(self, procedure: str, payload: dict, mutation: bool = False):
        """A tRPC call in superjson wire format; raises HaloError with the server's message."""
        path = f"/api/trpc/{procedure}"
        if mutation:
            body = self.request(path, {"json": payload})
        else:
            body = self.request(f"{path}?input={urllib.parse.quote(json.dumps({'json': payload}))}")
        if not isinstance(body, dict) or "result" not in body:
            message = ((body or {}).get("error") or {}).get("json", {}).get("message") if isinstance(body, dict) else None
            raise HaloError(f"{procedure} failed: {message or body}")
        return body["result"]["data"]["json"]

    def version(self) -> str:
        try:
            return str(self.request("/api/public/health").get("version") or "unknown")
        except (HaloError, urllib.error.URLError, ValueError):
            return "unknown"


def text_of(content) -> str:
    return content.strip() if isinstance(content, str) else ""


def parse_arguments(raw) -> dict:
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return {"raw": raw}
    return value if isinstance(value, dict) else {"value": value}


def tool_summary(messages: list[dict]) -> dict:
    """Tool calls of a conversation: all of them by name, and the MCP ones as the verifier counts them."""
    names, results = [], {}
    for message in messages:
        if message.get("role") == "assistant":
            names += [(call["id"], call["function"]["name"]) for call in message.get("toolCalls") or []]
        elif message.get("role") == "tool" and message.get("toolCallId"):
            content = message.get("content")
            results[message["toolCallId"]] = content if isinstance(content, str) else json.dumps(content)
    mcp = [(call_id, name) for call_id, name in names if name.startswith(MCP_PREFIX)]
    mcp_results = [results.get(call_id, "") for call_id, _ in mcp]
    return {
        "tool_calls": [name for _, name in names],
        "mcp_tool_calls": len(mcp),
        "mcp_tool_call_errors": sum('"isError":true' in r.replace(" ", "") for r in mcp_results),
        "mcp_tool_result_bytes": sum(len(r.encode()) for r in mcp_results),
    }


def trajectory(messages: list[dict], *, version: str, model: str | None, usage: dict | None, extra: dict) -> dict:
    """The conversation as ATIF: a step per user and assistant message, tool results on the calling step."""
    steps: list[dict] = []
    by_call: dict[str, dict] = {}
    for message in messages:
        role = message.get("role")
        if role == "user":
            steps.append({"step_id": len(steps) + 1, "source": "user", "message": text_of(message.get("content"))})
        elif role == "assistant":
            step = {"step_id": len(steps) + 1, "source": "agent", "message": text_of(message.get("content"))}
            if model:
                step["model_name"] = model
            calls = message.get("toolCalls") or []
            if calls:
                step["tool_calls"] = [{"tool_call_id": call["id"], "function_name": call["function"]["name"],
                                       "arguments": parse_arguments(call["function"].get("arguments"))} for call in calls]
                step["observation"] = {"results": []}
                by_call.update({call["id"]: step for call in calls})
            steps.append(step)
        elif role == "tool" and message.get("toolCallId") in by_call:
            content = message.get("content")
            by_call[message["toolCallId"]]["observation"]["results"].append({
                "source_call_id": message["toolCallId"],
                "content": content if isinstance(content, str) else json.dumps(content)})
    final = {"total_steps": len(steps)}
    if usage:
        final.update(total_prompt_tokens=usage["input_tokens"], total_completion_tokens=usage["output_tokens"],
                     total_cached_tokens=usage["cache_tokens"], total_cost_usd=usage["cost_usd"])
    agent = {"name": "halo", "version": version, **({"model_name": model} if model else {})}
    return {"schema_version": "ATIF-v1.8", "session_id": extra["conversation_id"], "agent": agent, "steps": steps,
            "final_metrics": final, "extra": extra}


def estimated_cost(model: str | None, tokens: dict) -> float | None:
    """Cost from the tokens, for a known model; None when the model has no price here."""
    name = (model or "").lower().split("/")[-1]
    regional = name.split(".")[0] in ("eu", "us", "apac", "au", "jp", "in", "ca") and ".anthropic." in name
    name = name.split("anthropic.")[-1].removesuffix(":0").removesuffix("-v1")
    price = PRICES.get(name)
    if not price:
        return None
    cost = (tokens["input"] * price["input"] + tokens["output"] * price["output"]
            + tokens["cache_write"] * price["cache_write"] + tokens["cache_read"] * price["cache_read"])
    return cost * (BEDROCK_REGIONAL if regional else 1)


def summarize_usage(generations: list[dict]) -> dict:
    """Tokens, cost and model of a run, from the generations of its trace."""
    def total(key: str) -> int:
        return int(sum((g.get("usageDetails") or {}).get(key) or 0 for g in generations))

    tokens = {"input": total("input"), "output": total("output"),
              "cache_read": total("cache_read_input_tokens"), "cache_write": total("cache_creation_input_tokens")}
    models: dict[str, int] = {}
    for g in generations:
        name = g.get("providedModelName") or g.get("model")
        if name:
            models[name] = models.get(name, 0) + int((g.get("usageDetails") or {}).get("total") or 0)
    model = max(models, key=models.get) if models else None
    # Per model call: the cost Langfuse computed, else an estimate from that call's tokens and model
    # (the conversation title comes from a smaller model). A call with neither leaves the total a
    # lower bound ("partial") instead of dropping the cost of the whole run.
    parts = []
    for g in generations:
        usage = g.get("usageDetails") or {}
        if isinstance(g.get("totalCost"), (int, float)) and g["totalCost"] > 0:
            parts.append(("trace", float(g["totalCost"])))
            continue
        estimate = estimated_cost(g.get("providedModelName") or g.get("model"), {
            "input": usage.get("input") or 0, "output": usage.get("output") or 0,
            "cache_read": usage.get("cache_read_input_tokens") or 0,
            "cache_write": usage.get("cache_creation_input_tokens") or 0})
        parts.append(("estimated", estimate) if estimate is not None else ("none", None))
    kinds = {kind for kind, _ in parts}
    known = [value for _, value in parts if value is not None]
    cost = float(sum(known)) if known else None
    source = "none" if not known else "partial" if "none" in kinds else "estimated" if "estimated" in kinds else "trace"
    return {"input_tokens": tokens["input"] + tokens["cache_read"] + tokens["cache_write"],
            "output_tokens": tokens["output"], "cache_tokens": tokens["cache_read"], "cost_usd": cost,
            "cost_source": source, "model": model, "model_calls": len(generations)}


def fetch_generations(host: str, trace_id: str, keys: tuple[str, str]) -> list[dict] | None:
    auth = "Basic " + base64.b64encode(":".join(keys).encode()).decode()
    out, cursor = [], None
    while True:
        params = {"traceId": trace_id, "type": "GENERATION", "fields": "core,usage,model", "limit": "100",
                  **({"cursor": cursor} if cursor else {})}
        request = urllib.request.Request(f"{host}/api/public/v2/observations?{urllib.parse.urlencode(params)}",
                                         headers={"Authorization": auth})
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                page = json.load(response)
        except (urllib.error.URLError, TimeoutError, ValueError):
            return None
        out += page.get("data") or []
        cursor = (page.get("meta") or {}).get("cursor")
        if not cursor:
            return out


def fetch_usage(host: str, trace_id: str, keys: tuple[str, str], wait_s: float = 90, sleep=None) -> dict | None:
    """Usage of a run once its trace stops changing (ingestion is asynchronous); None if it never shows up."""
    sleep = sleep or time.sleep
    previous, latest, deadline = None, None, time.monotonic() + wait_s
    while time.monotonic() < deadline:
        sleep(3)
        generations = fetch_generations(host, trace_id, keys)
        if not generations:
            continue
        usage = summarize_usage(generations)
        if usage == previous:
            return usage
        previous = latest = usage
    return latest


def run_halo(instruction: str, *, host: str, email: str, password: str, project_id: str,
             traces_keys: tuple[str, str] | None = None, timeout_s: float = TIMEOUT_S, sleep=None) -> dict:
    """One Halo turn. Returns {"summary", "trajectory", "answer"}; raises HaloError when no run could start."""
    sleep = sleep or time.sleep
    session = Session(host)
    session.sign_in(email, password)
    conversation_id = "aconv_" + uuid.uuid4().hex
    scope = {"projectId": project_id, "conversationId": conversation_id}
    started = time.monotonic()
    for attempt in range(8):
        try:
            root_run = session.trpc("inAppAgent.startRun", {**scope, "message": instruction, "context": []}, mutation=True)
            break
        except HaloError as error:
            # Langfuse caps the Halo runs in progress per user and organization: wait for a free slot.
            # Its daily limit on Halo runs is not worth waiting for.
            if attempt == 7 or "runs in progress" not in str(error):
                raise
            sleep(20)

    decided: set[str] = set()
    timed_out = False
    while True:
        sleep(POLL_S)
        snapshot = session.trpc("inAppAgent.getConversation", scope)
        pending = [p for p in snapshot.get("pendingToolApprovals") or []
                   if p["approvalRequest"]["toolCallId"] not in decided]
        for approval in pending:
            call_id = approval["approvalRequest"]["toolCallId"]
            session.trpc("inAppAgent.decideToolApproval",
                         {**scope, "runId": approval["runId"], "toolCallId": call_id, "approved": False}, mutation=True)
            decided.add(call_id)
        if pending:
            continue
        run = snapshot.get("latestRun")
        if run and run.get("status") in TERMINAL:
            break
        if time.monotonic() - started > timeout_s:
            timed_out = True
            if run:
                try:
                    session.trpc("inAppAgent.cancelRun", {**scope, "runId": run["id"]}, mutation=True)
                except HaloError:
                    pass
            break

    seconds = round(time.monotonic() - started, 1)
    messages = snapshot.get("messages") or []
    run = snapshot.get("latestRun") or {}
    answers = [text_of(m.get("content")) for m in messages if m.get("role") == "assistant"]
    answer = next((a for a in reversed(answers) if a), "")
    # Continuation runs after an approval share the root run's trace.
    trace_id = f"{root_run['runId']}-trace"
    usage = fetch_usage(session.host, trace_id, traces_keys, sleep=sleep) if traces_keys else None
    summary = {
        "status": "TIMED_OUT" if timed_out else run.get("status"), "error_code": run.get("errorCode"),
        "seconds": seconds, "conversation_id": conversation_id, "run_id": run.get("id"), "trace_id": trace_id,
        "host": session.host, "project_id": project_id, "langfuse_version": session.version(),
        "approvals_rejected": len(decided), **tool_summary(messages),
        **(usage or {"input_tokens": None, "output_tokens": None, "cache_tokens": None, "cost_usd": None,
                     "cost_source": "none", "model": None, "model_calls": None}),
    }
    extra = {key: summary[key] for key in ("conversation_id", "run_id", "trace_id", "status", "error_code", "seconds",
                                           "host", "cost_source")}
    return {"summary": summary, "answer": answer,
            "trajectory": trajectory(messages, version=summary["langfuse_version"], model=summary["model"],
                                     usage=usage, extra=extra)}


class HaloAgent(BaseAgent):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Halo reads the project through the deployment's own MCP tools, not the task's server.
        self.mcp_servers = []
        self._version: str | None = None

    @staticmethod
    def name() -> str:
        return "halo"

    def version(self) -> str | None:
        """The Langfuse version Halo ran in, known after the run."""
        return self._version

    async def setup(self, environment: BaseEnvironment) -> None:
        missing = [name for name in ENV if not os.environ.get(name)]
        if missing:
            raise ValueError(f"Halo needs {', '.join(missing)}: run it with `run_suite.py <mcp-cost|langfuse-knowledge> --agent halo --langfuse-pr <n>`")

    async def run(self, instruction: str, environment: BaseEnvironment, context: AgentContext) -> None:
        keys = (os.environ.get("HALO_TRACES_PUBLIC_KEY"), os.environ.get("HALO_TRACES_SECRET_KEY"))
        result = await asyncio.to_thread(
            run_halo, instruction, host=os.environ["HALO_HOST"], email=os.environ["HALO_EMAIL"],
            password=os.environ["HALO_PASSWORD"], project_id=os.environ["HALO_PROJECT_ID"],
            traces_keys=keys if all(keys) else None)
        summary = result["summary"]
        self._version = summary["langfuse_version"]
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        files = {
            "trajectory.json": json.dumps(result["trajectory"], indent=2),
            "halo.json": json.dumps(summary, indent=2),
            "halo.txt": json.dumps({"type": "result", "result": result["answer"]}) + "\n",
        }
        # The verifier reads the sandbox's copy of the agent logs, so they go there as well.
        await environment.exec(f"mkdir -p {self.environment_logs_dir}")
        for name, text in files.items():
            (self.logs_dir / name).write_text(text)
            await environment.upload_file(self.logs_dir / name, f"{self.environment_logs_dir}/{name}")
        if summary["status"] != "SUCCEEDED":
            raise HaloError(f"Halo run {summary['run_id']} ended {summary['status']}"
                            + (f" ({summary['error_code']})" if summary.get("error_code") else ""))

    def populate_context_post_run(self, context: AgentContext) -> None:
        path = Path(self.logs_dir) / "halo.json"
        if not path.exists():
            return
        summary = json.loads(path.read_text())
        context.n_input_tokens = summary.get("input_tokens")
        context.n_cache_tokens = summary.get("cache_tokens")
        context.n_output_tokens = summary.get("output_tokens")
        context.cost_usd = summary.get("cost_usd")
