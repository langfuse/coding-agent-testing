from pathlib import Path

from support_agent import config

PROMPT_DIR = Path(__file__).resolve().parent.parent / "prompts"
ACTIVE_VERSION = "current"


def load_template(version: str = ACTIVE_VERSION) -> str:
    text = (PROMPT_DIR / f"{version}.md").read_text()
    # Drop the leading HTML comment that records deployment history.
    if text.startswith("<!--"):
        text = text.split("-->", 1)[1]
    return text.strip()


def render(version: str = ACTIVE_VERSION, *, customer_first_name: str) -> str:
    return load_template(version).format(
        assistant_name=config.ASSISTANT_NAME,
        company_name=config.COMPANY_NAME,
        today=config.today(),
        customer_first_name=customer_first_name,
        escalation_hours=config.ESCALATION_HOURS,
    )
