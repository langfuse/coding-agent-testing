"""Support-answer application with recorded responses and an optional live path."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).parent


def answer(case_id: str, version: str = "candidate", live: bool = False) -> dict:
    cases = json.loads((ROOT / "cases.json").read_text())
    case = next(c for c in cases if c["id"] == case_id)
    context = case["context"]
    if live:
        prompts = json.loads((ROOT / "prompts.json").read_text())
        body = {
            "model": os.environ["MODEL_NAME"],
            "messages": [
                {"role": "system", "content": prompts[version]},
                {"role": "user", "content": f"Sources: {context}\nQuestion: {case['question']}"},
            ],
        }
        request = Request(
            os.environ.get("MODEL_BASE_URL", "https://api.openai.com/v1") + "/chat/completions",
            data=json.dumps(body).encode(),
            headers={
                "Authorization": "Bearer " + os.environ.get("OPENAI_API_KEY", "local"),
                "Content-Type": "application/json",
            },
        )
        with urlopen(request, timeout=60) as response:
            output = json.load(response)
        text = output["choices"][0]["message"]["content"]
        usage = output.get("usage", {})
    else:
        text = case["recorded_outputs"][version]
        usage = {"recorded": True}
    return {
        "case_id": case_id,
        "version": version,
        "answer": text,
        "retrieved_context": context,
        "usage": usage,
        "live": live,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--case", default="refund-window")
    parser.add_argument("--version", choices=["baseline", "candidate"], default="candidate")
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    print(json.dumps(answer(args.case, args.version, args.live)))
