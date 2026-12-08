import os
from datetime import date

COMPANY_NAME = "Northpeak Outdoor"
ASSISTANT_NAME = "Peak"
ESCALATION_HOURS = 24


def model_name() -> str:
    return os.environ.get("LLM_MODEL", "gpt-4.1-mini")


def model_endpoint() -> dict:
    """Credentials for the OpenAI-compatible endpoint the assistant calls."""
    return {"base_url": os.environ["LLM_BASE_URL"], "api_key": os.environ["LLM_API_KEY"]}


def today() -> str:
    return os.environ.get("SUPPORT_TODAY", date.today().isoformat())
