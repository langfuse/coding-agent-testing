// Thumbs up/down from the chat widget.
export async function POST(req: Request) {
  const { chatId, messageId, rating } = await req.json();
  // TODO: store this somewhere useful
  console.log("feedback", { chatId, messageId, rating, at: new Date().toISOString() });
  return Response.json({ ok: true });
}
