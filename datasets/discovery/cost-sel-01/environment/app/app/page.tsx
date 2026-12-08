"use client";

import { useChat } from "@ai-sdk/react";
import { useState } from "react";

export default function HelpChat() {
  const { id, messages, sendMessage, status } = useChat();
  const [input, setInput] = useState("");
  const [rated, setRated] = useState<Record<string, "up" | "down">>({});

  async function rate(messageId: string, rating: "up" | "down") {
    setRated((r) => ({ ...r, [messageId]: rating }));
    await fetch("/api/feedback", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ chatId: id, messageId, rating }),
    });
  }

  return (
    <main style={{ maxWidth: 640, margin: "40px auto", background: "white", borderRadius: 12, padding: 24 }}>
      <h1 style={{ fontSize: 20 }}>Parcelly Help</h1>
      {messages.map((m) => (
        <div key={m.id} style={{ margin: "12px 0" }}>
          <strong>{m.role === "user" ? "You" : "Parcel"}</strong>
          {m.parts.map((part, i) => (part.type === "text" ? <p key={i} style={{ whiteSpace: "pre-wrap" }}>{part.text}</p> : null))}
          {m.role === "assistant" && status === "ready" && (
            <div>
              <button aria-label="helpful" disabled={!!rated[m.id]} onClick={() => rate(m.id, "up")}>👍</button>{" "}
              <button aria-label="not helpful" disabled={!!rated[m.id]} onClick={() => rate(m.id, "down")}>👎</button>
            </div>
          )}
        </div>
      ))}
      <form
        onSubmit={(e) => {
          e.preventDefault();
          if (!input.trim()) return;
          sendMessage({ text: input });
          setInput("");
        }}
      >
        <input
          value={input}
          onChange={(e) => setInput(e.target.value)}
          placeholder="Ask about labels, carriers, plans…"
          style={{ width: "100%", padding: 10, borderRadius: 8, border: "1px solid #ccc" }}
        />
      </form>
    </main>
  );
}
