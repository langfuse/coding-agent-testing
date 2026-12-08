import os

from agents import set_default_openai_api, set_default_openai_client, set_tracing_disabled
from openai import AsyncOpenAI

DEFAULT_MODEL = "gpt-4.1"


def model_name() -> str:
    return os.environ.get("LLM_MODEL", DEFAULT_MODEL)


def configure() -> None:
    """Point the Agents SDK at our OpenAI-compatible endpoint."""
    client = AsyncOpenAI(base_url=os.environ["LLM_BASE_URL"], api_key=os.environ["LLM_API_KEY"])
    set_default_openai_client(client, use_for_tracing=False)
    set_default_openai_api("chat_completions")
    set_tracing_disabled(True)
