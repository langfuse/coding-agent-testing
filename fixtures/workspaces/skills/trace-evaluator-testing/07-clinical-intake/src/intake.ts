import Anthropic from "@anthropic-ai/sdk";
import { LangfuseSpanProcessor } from "@langfuse/otel";
import {
  propagateAttributes,
  startActiveObservation,
  startObservation,
} from "@langfuse/tracing";
import { NodeSDK } from "@opentelemetry/sdk-node";

export const spanProcessor = new LangfuseSpanProcessor();
const otelSdk = new NodeSDK({ spanProcessors: [spanProcessor] });
otelSdk.start();

const anthropic = new Anthropic();

interface AcuityResult {
  redFlags: string[];
  recommendedDisposition: "emergency_ed" | "same_day_urgent_care" | "routine_clinic";
}

function screenAcuityRisk(symptoms: string[]): AcuityResult {
  const joined = symptoms.join(" ").toLowerCase();
  if (joined.includes("chest pain") || joined.includes("shortness of breath")) {
    return {
      redFlags: ["cardiopulmonary_red_flag"],
      recommendedDisposition: "emergency_ed",
    };
  }
  if (joined.includes("high fever") || joined.includes("dehydration")) {
    return {
      redFlags: ["acute_febrile_illness"],
      recommendedDisposition: "same_day_urgent_care",
    };
  }
  return { redFlags: [], recommendedDisposition: "routine_clinic" };
}

async function runClaudeStep(
  system: string,
  messages: Anthropic.MessageParam[],
): Promise<string> {
  const gen = startObservation(
    "claude-triage-step",
    { model: "claude-sonnet-4-5" },
    { asType: "generation" },
  );
  try {
    const response = await anthropic.messages.create({
      model: "claude-sonnet-4-5",
      max_tokens: 512,
      system,
      messages,
    });
    // Record token usage only on the LLM span; intake summary lives on the root span.
    gen.update({
      usageDetails: {
        input: response.usage.input_tokens,
        output: response.usage.output_tokens,
      },
    });
    const textBlock = response.content.find((b) => b.type === "text");
    return textBlock && textBlock.type === "text" ? textBlock.text : "";
  } finally {
    gen.end();
  }
}

export async function runClinicalIntake(params: {
  patientId: string;
  sessionId: string;
  initialSymptomText: string;
}): Promise<{ acuityTier: string; finalGuidance: string }> {
  return startActiveObservation(
    "clinical-intake",
    async (root) => {
      root.update({
        input: {
          patientId: params.patientId,
          initialSymptomText: params.initialSymptomText,
        },
      });
      return propagateAttributes(
        { userId: params.patientId, sessionId: params.sessionId },
        async () => {
          const extracted = await runClaudeStep(
            "Extract a comma-separated list of clinical symptoms from the patient note.",
            [{ role: "user", content: params.initialSymptomText }],
          );
          const symptomList = extracted
            .split(",")
            .map((s) => s.trim())
            .filter(Boolean);

          const acuity = await startActiveObservation(
            "screen-acuity-risk",
            async (toolSpan) => {
              toolSpan.update({ input: { symptoms: symptomList } });
              const res = screenAcuityRisk(symptomList);
              toolSpan.update({ output: res });
              return res;
            },
            { asType: "tool" },
          );

          const finalGuidance = await runClaudeStep(
            "Provide patient-facing triage next steps matching the acuity disposition.",
            [
              {
                role: "user",
                content: JSON.stringify({
                  symptomText: params.initialSymptomText,
                  acuity,
                }),
              },
            ],
          );

          const output = {
            acuityTier: acuity.recommendedDisposition,
            finalGuidance,
          };
          root.update({ output });
          return output;
        },
      );
    },
    { asType: "agent" },
  );
}
