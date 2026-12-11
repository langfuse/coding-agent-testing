import { convertToModelMessages, stepCountIs, streamText, type UIMessage } from "ai";

import { MODEL, provider, tools } from "@/lib/assistant";
import { ACTIVE_PROMPT, PROMPTS } from "@/lib/prompts";

export const maxDuration = 30;

export async function POST(req: Request) {
  const { messages }: { messages: UIMessage[] } = await req.json();

  const result = streamText({
    model: provider(MODEL),
    system: PROMPTS[ACTIVE_PROMPT],
    messages: await convertToModelMessages(messages),
    tools,
    stopWhen: stepCountIs(4),
  });

  return result.toUIMessageStreamResponse();
}
