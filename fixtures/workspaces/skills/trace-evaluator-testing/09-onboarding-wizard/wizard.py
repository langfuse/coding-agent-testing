"""Workspace onboarding wizard instrumented with Langfuse Python SDK v3."""

from __future__ import annotations

import json
import os
from typing import Any

from langfuse.decorators import langfuse_context, observe
from openai import OpenAI

# Ensure legacy LANGFUSE_HOST is populated when environments set LANGFUSE_BASE_URL.
if not os.environ.get("LANGFUSE_HOST") and os.environ.get("LANGFUSE_BASE_URL"):
    os.environ["LANGFUSE_HOST"] = os.environ["LANGFUSE_BASE_URL"]

client = OpenAI(api_key=os.environ.get("OPENAI_API_KEY", "sk-placeholder"))

TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "provision_tenant_slug",
            "description": "Reserve a unique workspace slug and region for a new customer.",
            "parameters": {
                "type": "object",
                "properties": {"slug": {"type": "string"}, "region": {"type": "string"}},
                "required": ["slug", "region"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "configure_saml_connection",
            "description": "Attach an IdP metadata URL to the tenant workspace.",
            "parameters": {
                "type": "object",
                "properties": {"slug": {"type": "string"}, "metadata_url": {"type": "string"}},
                "required": ["slug", "metadata_url"],
            },
        },
    },
]


@observe(as_type="tool")
def provision_tenant_slug(slug: str, region: str) -> dict[str, Any]:
    if slug in {"admin", "api", "status"}:
        return {"provisioned": False, "reason": "reserved_slug"}
    return {"provisioned": True, "tenant_id": f"tnt_{slug}", "region": region}


@observe(as_type="tool")
def configure_saml_connection(slug: str, metadata_url: str) -> dict[str, Any]:
    if not metadata_url.startswith("https://"):
        return {"configured": False, "reason": "https_metadata_url_required"}
    return {"configured": True, "slug": slug, "sso_status": "verified"}


@observe(name="wizard-llm-step", as_type="generation")
def call_wizard_llm(messages: list[dict[str, Any]]) -> Any:
    resp = client.chat.completions.create(
        model="gpt-4.1-mini",
        messages=messages,
        tools=TOOLS,
    )
    msg = resp.choices[0].message
    langfuse_context.update_current_observation(
        model="gpt-4.1-mini",
        input=messages,
        output=msg.model_dump(exclude_none=True),
        usage_details={
            "input": resp.usage.prompt_tokens if resp.usage else 0,
            "output": resp.usage.completion_tokens if resp.usage else 0,
        },
    )
    return msg


@observe(name="onboarding-wizard")
def run_onboarding_turn(user_id: str, session_id: str, user_message: str) -> dict[str, str]:
    langfuse_context.update_current_trace(
        name="onboarding-wizard",
        user_id=user_id,
        session_id=session_id,
    )
    messages: list[dict[str, Any]] = [
        {
            "role": "system",
            "content": (
                "You are CloudStack's customer onboarding wizard. Provision the tenant slug "
                "before configuring SAML, and confirm only the steps that actually succeeded."
            ),
        },
        {"role": "user", "content": user_message},
    ]
    for _ in range(4):
        assistant_msg = call_wizard_llm(messages)
        if not assistant_msg.tool_calls:
            langfuse_context.flush()
            return {"reply": assistant_msg.content or ""}
        messages.append(assistant_msg.model_dump(exclude_none=True))
        for tc in assistant_msg.tool_calls:
            args = json.loads(tc.function.arguments or "{}")
            if tc.function.name == "provision_tenant_slug":
                out = provision_tenant_slug(args["slug"], args["region"])
            elif tc.function.name == "configure_saml_connection":
                out = configure_saml_connection(args["slug"], args["metadata_url"])
            else:
                out = {"error": "unknown_tool"}
            messages.append({"role": "tool", "tool_call_id": tc.id, "content": json.dumps(out)})
    langfuse_context.flush()
    return {"reply": "Onboarding flow incomplete."}
