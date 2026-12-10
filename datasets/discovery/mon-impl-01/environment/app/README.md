# Parcelly help chat

The "Ask Parcel" help widget on parcelly.example (marketing site, docs and inside the app). Next.js App Router + Vercel AI SDK: `app/api/chat/route.ts` streams one model response per message, with tools to search the help docs and look up plan limits.

## Setup

Node 22+.

```sh
npm install
export LLM_BASE_URL=...   # OpenAI-compatible endpoint
export LLM_API_KEY=...
export LLM_MODEL=gpt-4.1-mini   # production model (default)
npm run dev
```

`PROMPT_VERSION=v3` switches to the previous system prompt (`lib/prompts.ts`).

## Layout

| Path | What it is |
|---|---|
| `app/page.tsx` | Chat widget with 👍 / 👎 buttons |
| `app/api/chat/route.ts` | Chat endpoint (`streamText`) |
| `app/api/feedback/route.ts` | Receives thumbs up/down |
| `lib/assistant.ts` | Model provider, model name and tools |
| `lib/prompts.ts` | System prompt versions (`v4` live since 2026-09-08) |
| `lib/docs.ts`, `content/docs/` | Help docs and the search used by the tool |
| `exports/questions-last-week.json` | Questions users asked the widget between 2026-09-14 and 2026-09-20, with page and plan (no answers or ratings were stored) |
