"""Northwind support bot: answers customer questions with knowledge-base context."""

from __future__ import annotations

import os

from flask import Flask, jsonify, request
from openai import OpenAI

from knowledge_base import search

SYSTEM_PROMPT = (
    "You are Northwind's support assistant. Answer using the knowledge base "
    "excerpts provided. Be concise and friendly. If you are unsure, say so and "
    "offer to connect the customer with a human agent."
)

app = Flask(__name__)
client = OpenAI(api_key=os.environ.get("OPENAI_API_KEY", "missing"))


def answer(message: str) -> str:
    excerpts = "\n".join(search(message))
    completion = client.chat.completions.create(
        model="gpt-5.5-mini",
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"Knowledge base:\n{excerpts}\n\nCustomer: {message}"},
        ],
    )
    return completion.choices[0].message.content or ""


@app.post("/chat")
def chat():
    body = request.get_json(force=True)
    return jsonify({"answer": answer(body["message"])})


if __name__ == "__main__":
    app.run(port=8000)
