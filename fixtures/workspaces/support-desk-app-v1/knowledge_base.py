"""Tiny in-memory knowledge base used by the support bot."""

ARTICLES = {
    "refunds": "Refunds are processed within 5 business days after we receive the item.",
    "shipping": "We ship to the US and Canada. Canadian orders may incur import duties.",
    "passwords": "Use the 'Forgot password' link on the login page to reset your password.",
    "invoices": "Invoices are available in your account under Orders.",
}


def search(message: str, limit: int = 2) -> list[str]:
    words = set(message.lower().split())
    ranked = sorted(ARTICLES.items(), key=lambda kv: -len(words & set(kv[1].lower().split())))
    return [text for _, text in ranked[:limit]]
