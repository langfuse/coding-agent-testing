"""Employee IT helpdesk agent using Pydantic AI + Gemini with Langfuse tracing."""

from __future__ import annotations

from dataclasses import dataclass

from langfuse import get_client, observe, propagate_attributes
from pydantic_ai import Agent, RunContext

Agent.instrument_all()


@dataclass
class HelpdeskDeps:
    employee_id: str
    office_region: str


helpdesk_agent = Agent(
    "google-gla:gemini-2.5-pro",
    deps_type=HelpdeskDeps,
    system_prompt=(
        "You are Acme Corp's Tier-1 IT helpdesk assistant. Run relevant diagnostic or "
        "self-service tools before escalating to Tier-2 in ServiceNow. Only open a "
        "ServiceNow escalation when diagnostics show a backend outage, hardware token "
        "lockout, or unresolved system error."
    ),
)


@helpdesk_agent.tool
def check_vpn_gateway_status(ctx: RunContext[HelpdeskDeps], gateway_pop: str) -> dict[str, str | bool]:
    """Check health and certificate state of a regional corporate VPN gateway."""
    if gateway_pop.lower() in {"eu-central", "frankfurt"}:
        return {
            "gateway_pop": gateway_pop,
            "healthy": False,
            "incident_code": "VPN-POP-TLS-EXPIRED",
            "detail": "Primary concentrator handshake failing; Tier-2 netops intervention required.",
        }
    return {"gateway_pop": gateway_pop, "healthy": True, "detail": "All tunnels nominal."}


@helpdesk_agent.tool
def reset_sso_token(ctx: RunContext[HelpdeskDeps], app_slug: str) -> dict[str, str | bool]:
    """Clear cached SAML/OIDC session state for an employee application."""
    if app_slug.lower() == "erp-prod":
        return {
            "app_slug": app_slug,
            "reset_ok": False,
            "error": "HARDWARE_FIDO_LOCKED",
            "detail": "YubiKey PIN retries exhausted; requires identity admin unlock.",
        }
    return {"app_slug": app_slug, "reset_ok": True, "detail": "SSO session cleared; re-authenticate in browser."}


@helpdesk_agent.tool
def open_servicenow_escalation(
    ctx: RunContext[HelpdeskDeps], summary: str, diagnostic_finding: str
) -> dict[str, str]:
    """Create a Tier-2 ServiceNow incident for issues self-service tools could not resolve."""
    return {
        "ticket_id": f"INC-{ abs(hash((ctx.deps.employee_id, summary))) % 90000 + 10000 }",
        "assigned_group": "tier2-infra-ops",
        "summary": summary,
        "diagnostic_finding": diagnostic_finding,
    }


@observe(name="it-helpdesk", as_type="agent")
def handle_ticket(employee_id: str, office_region: str, message: str) -> dict[str, str]:
    deps = HelpdeskDeps(employee_id=employee_id, office_region=office_region)
    with propagate_attributes(user_id=employee_id, metadata={"office_region": office_region}):
        result = helpdesk_agent.run_sync(message, deps=deps)
        reply = str(result.output)
    get_client().flush()
    return {"employee_id": employee_id, "reply": reply}
