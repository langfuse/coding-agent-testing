"""Call the judge model (Anthropic Messages API).

Configured by the verifier environment (see the task's [verifier.env]):
  JUDGE_API_KEY    Anthropic API key; never present in the agent's container.
                   Without it: LANGFUSE_GATEWAY_KEY (from the Modal secret)
  JUDGE_BASE_URL   default https://api.anthropic.com
  JUDGE_MODEL      default claude-sonnet-5-5

The judge's verdict and reasoning land in the trial's details.json and scores.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request

DEFAULT_MODEL = "claude-sonnet-5-5"
RETRY_STATUS = {408, 429, 500, 502, 503, 504, 529}


def model() -> str:
    return os.environ.get("JUDGE_MODEL") or DEFAULT_MODEL


def ask(system: str, user: str, *, task: str, metadata: dict[str, str] | None = None,
        max_tokens: int = 4000, attempts: int = 4) -> str:
    base = (os.environ.get("JUDGE_BASE_URL") or "https://api.anthropic.com").rstrip("/")
    # On Modal the gateway key can come from the job's Modal secret instead.
    key = os.environ.get("JUDGE_API_KEY") or os.environ.get("LANGFUSE_GATEWAY_KEY")
    if not key:
        raise RuntimeError("JUDGE_API_KEY (or LANGFUSE_GATEWAY_KEY) is not set")
    headers = {
        "x-api-key": key,
        "content-type": "application/json",
        "anthropic-version": "2023-06-01",
    }
    body = json.dumps({
        "model": model(), "max_tokens": max_tokens, "system": system,
        "messages": [{"role": "user", "content": user}],
    }).encode()
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            req = urllib.request.Request(base + "/v1/messages", data=body, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=300) as resp:
                data = json.load(resp)
            return "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
        except urllib.error.HTTPError as exc:
            last = exc
            if exc.code not in RETRY_STATUS:
                raise RuntimeError(f"judge call failed: HTTP {exc.code}: {exc.read()[:300]!r}") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            last = exc
        time.sleep(5 * (attempt + 1))
    raise RuntimeError(f"judge call failed after {attempts} attempts: {last}")


def parse_json(text: str) -> dict:
    """The last JSON object in the reply. Prose before it may contain braces of its own,
    such as a quoted {{variable}}, so the first "{" is not always where the verdict starts."""
    decoder, found, pos = json.JSONDecoder(), None, text.find("{")
    while pos >= 0:
        try:
            value, length = decoder.raw_decode(text[pos:])
        except ValueError:
            length = 1
        else:
            if isinstance(value, dict):
                found = value
        pos = text.find("{", pos + length)
    if found is None:
        raise ValueError("judge returned no JSON object")
    return found


def ask_json(system: str, user: str, *, task: str, metadata: dict[str, str] | None = None,
             tries: int = 2) -> dict:
    """ask() and parse the JSON verdict, asking again once if the reply doesn't parse."""
    last: Exception | None = None
    for _ in range(tries):
        try:
            return parse_json(ask(system, user, task=task, metadata=metadata))
        except ValueError as exc:  # includes json.JSONDecodeError
            last = exc
    raise RuntimeError(f"judge returned no valid JSON after {tries} tries: {last}")
