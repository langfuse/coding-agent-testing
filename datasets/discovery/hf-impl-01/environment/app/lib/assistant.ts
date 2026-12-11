import { createOpenAI } from "@ai-sdk/openai";
import { tool } from "ai";
import { z } from "zod";

import { searchDocs } from "./docs";

export const provider = createOpenAI({
  baseURL: process.env.LLM_BASE_URL,
  apiKey: process.env.LLM_API_KEY,
});

export const MODEL = process.env.LLM_MODEL ?? "gpt-4.1-mini";

const PLANS = {
  starter: { price: "Free", labels: "50 / month", users: 1, batchPrint: 25, api: false, returnsPortal: false },
  growth: { price: "$29 / month", labels: "1,000 / month", users: 3, batchPrint: 250, api: "1,000 req/h", returnsPortal: true },
  pro: { price: "$79 / month", labels: "Unlimited", users: 10, batchPrint: 250, api: "10,000 req/h", returnsPortal: true },
};

export const tools = {
  searchDocs: tool({
    description: "Search the Parcelly help docs.",
    inputSchema: z.object({ query: z.string() }),
    execute: async ({ query }) => searchDocs(query),
  }),
  getPlan: tool({
    description: "Get price and limits for a Parcelly plan.",
    inputSchema: z.object({ plan: z.enum(["starter", "growth", "pro"]) }),
    execute: async ({ plan }) => PLANS[plan],
  }),
};
