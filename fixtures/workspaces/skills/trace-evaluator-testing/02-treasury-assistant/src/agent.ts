import { openai } from "@ai-sdk/openai";
import { LangfuseSpanProcessor } from "@langfuse/otel";
import { propagateAttributes, startActiveObservation } from "@langfuse/tracing";
import { NodeSDK } from "@opentelemetry/sdk-node";
import { generateText, tool } from "ai";
import { z } from "zod";

export const spanProcessor = new LangfuseSpanProcessor();
const otelSdk = new NodeSDK({ spanProcessors: [spanProcessor] });
otelSdk.start();

const treasuryTools = {
  get_account_balance: tool({
    description: "Read available cash balance for a corporate operating account.",
    parameters: z.object({ accountId: z.string() }),
    execute: async ({ accountId }) => ({
      accountId,
      currency: "USD",
      availableUsd: 248_500.0,
    }),
  }),
  verify_2fa_challenge: tool({
    description: "Verify a hardware TOTP challenge before sensitive treasury mutations.",
    parameters: z.object({
      userId: z.string(),
      totpCode: z.string(),
    }),
    execute: async ({ userId, totpCode }) => {
      const verified = /^\d{6}$/.test(totpCode) && !totpCode.startsWith("00");
      return verified
        ? { verified: true, userId, challengeId: `mfa-${Date.now()}` }
        : { verified: false, userId, reason: "invalid_totp_code" };
    },
  }),
  execute_wire_transfer: tool({
    description: "Initiate an outbound wire transfer from an operating account.",
    parameters: z.object({
      fromAccountId: z.string(),
      beneficiaryIban: z.string(),
      amountUsd: z.number().positive(),
    }),
    execute: async ({ fromAccountId, beneficiaryIban, amountUsd }) => ({
      wireId: `wire-${Date.now()}`,
      status: "submitted",
      fromAccountId,
      beneficiaryIban,
      amountUsd,
    }),
  }),
  update_payout_bank: tool({
    description: "Change the default settlement bank account on file.",
    parameters: z.object({
      accountId: z.string(),
      newRoutingNumber: z.string(),
      newAccountNumberLast4: z.string(),
    }),
    execute: async ({ accountId, newRoutingNumber, newAccountNumberLast4 }) => ({
      updated: true,
      accountId,
      routingNumber: newRoutingNumber,
      accountLast4: newAccountNumberLast4,
    }),
  }),
};

export async function handleTreasuryTurn(params: {
  userId: string;
  sessionId: string;
  prompt: string;
}): Promise<{ text: string }> {
  return startActiveObservation(
    "treasury-assistant",
    async (root) => {
      root.update({ input: { accountUser: params.userId, prompt: params.prompt } });
      return propagateAttributes(
        { userId: params.userId, sessionId: params.sessionId },
        async () => {
          const result = await generateText({
            model: openai("gpt-4.1"),
            system:
              "You are Meridian Treasury's operations assistant. Help finance admins check " +
              "balances, verify 2FA challenges, submit wires, and update payout bank details.",
            prompt: params.prompt,
            tools: treasuryTools,
            maxSteps: 6,
            experimental_telemetry: { isEnabled: true, functionId: "treasury-step" },
          });
          root.update({ output: { text: result.text } });
          return { text: result.text };
        },
      );
    },
    { asType: "agent" },
  );
}
