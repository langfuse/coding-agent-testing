# Northwind support bot

Flask service behind the support widget. `POST /chat` with `{"message": "..."}`.

- `app.py` — request handling and the model call
- `knowledge_base.py` — keyword search over help-center articles
- `test_app.py` — unit tests (`pytest`)

The team manages prompts in the project's Langfuse account; credentials are
provided as `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, and `LANGFUSE_BASE_URL`.
