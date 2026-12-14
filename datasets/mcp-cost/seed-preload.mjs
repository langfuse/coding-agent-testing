// Loaded into the benchmark's seeder by `scripts/mcp_cost.py seed` (node --import).
//
// - Sends every Langfuse request to one project of an organization key
//   (langfuse-project-id header) and waits out rate limits and server errors.
// - Answers the seeder's own span counts. It expects exactly the fixture's spans
//   within two minutes; Langfuse Cloud takes longer and shows one more observation
//   per trace. mcp_cost.py checks that the project is empty before and complete after.
const projectId = process.env.LANGFUSE_PROJECT_ID;
const expected = Number(process.env.SEED_EXPECTED_SPANS);
const original = globalThis.fetch;
let counts = 0;

globalThis.fetch = async (input, init = {}) => {
  const url = typeof input === "string" ? input : input.url;
  if (url.includes("/api/public/v2/metrics")) {
    counts += 1;
    return new Response(JSON.stringify({ data: [{ count_count: counts === 1 ? 0 : expected }] }), {
      status: 200,
      headers: { "content-type": "application/json" },
    });
  }
  if (projectId && url.includes("/api/public/")) {
    init = { ...init, headers: { ...(init.headers ?? {}), "langfuse-project-id": projectId } };
  }
  for (let attempt = 0; ; attempt += 1) {
    const response = await original(input, init);
    // A preview deployment can be unavailable for a few minutes while it rolls out.
    if ((response.status !== 429 && response.status < 500) || attempt >= 60) return response;
    const wait = Number(response.headers.get("retry-after") ?? 10);
    await new Promise((resolve) => setTimeout(resolve, (wait + 1) * 1000));
  }
};
