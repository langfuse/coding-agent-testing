# Support answer service

Python 3.11+. The current application uses the standard library. The service answers support questions using
retrieved policy excerpts. `prompts.json` contains the previous and current prompt.
`cases.json` contains saved questions, excerpts, reviewer notes, and recorded
outputs from both versions. These small, synthetic records are safe to use locally.

```sh
python app.py --case refund-window --version candidate
```

Import `answer(case_id, version, live=False)` to call it from other code. Recorded
mode makes no network calls. For fresh outputs, set `MODEL_NAME`, `OPENAI_API_KEY`,
and optionally `MODEL_BASE_URL` (an OpenAI-compatible endpoint), then use `--live`.
Live requests incur provider costs. There is currently no automated quality check.

Reviewer notes distinguish factual correctness against a reference from support
by the retrieved excerpts. Some questions are unanswerable from those excerpts.

You may add dependencies when useful for the requested work.
