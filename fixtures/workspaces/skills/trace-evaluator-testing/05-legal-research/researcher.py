"""Multi-hop legal research agent with query planning, retrieval, and synthesis."""

from __future__ import annotations

from typing import Any

from langfuse import get_client, observe
from langfuse.openai import OpenAI

client = OpenAI()

CORPUS: list[dict[str, str]] = [
    {
        "citation": "Apex Logistics v. Harbor Freight Lines, 412 F.3d 208 (2d Cir. 2019)",
        "holding": "Limitation-of-liability clauses in commercial bills of lading are enforceable when shipper had reasonable notice and an opportunity to declare higher value.",
    },
    {
        "citation": "Meridian BioLabs v. Solis, 88 F.4th 514 (9th Cir. 2023)",
        "holding": "Post-employment non-solicitation covenants exceeding twelve months require individualized trade-secret nexus findings.",
    },
]


@observe(name="case-law-search", as_type="retriever")
def search_case_law(search_query: str) -> list[dict[str, str]]:
    q = search_query.lower()
    matches = [doc for doc in CORPUS if any(tok in doc["holding"].lower() for tok in q.split()[:4])]
    return matches or CORPUS[:1]


@observe(name="query-planner", as_type="generation")
def plan_search_query(question: str) -> str:
    resp = client.chat.completions.create(
        model="gpt-5-mini",
        messages=[
            {"role": "system", "content": "Rewrite the legal question into a concise Boolean case-law search query."},
            {"role": "user", "content": question},
        ],
    )
    return resp.choices[0].message.content or question


@observe(name="holdings-synthesizer", as_type="generation")
def synthesize_memo(question: str, authorities: list[dict[str, str]], deep_synthesis: bool = True) -> str:
    model_name = "gpt-5" if deep_synthesis else "gpt-5-mini"
    formatted = "\n".join(f"- {a['citation']}: {a['holding']}" for a in authorities)
    resp = client.chat.completions.create(
        model=model_name,
        messages=[
            {
                "role": "system",
                "content": (
                    "Draft an objective legal research memo answering the question strictly "
                    "from the provided authorities, citing each case accurately."
                ),
            },
            {"role": "user", "content": f"Question: {question}\n\nAuthorities:\n{formatted}"},
        ],
    )
    return resp.choices[0].message.content or ""


@observe(name="legal-research", as_type="agent")
def run_legal_research(
    matter_id: str,
    customer_tier: str,
    practice_area: str,
    question: str,
    *,
    deep_synthesis: bool = True,
) -> dict[str, Any]:
    langfuse = get_client()
    # Attach account metadata on the root agent observation for this matter.
    langfuse.update_current_span(
        metadata={
            "matter_id": matter_id,
            "customer_tier": customer_tier,
            "practice_area": practice_area,
        }
    )
    planned_query = plan_search_query(question)
    authorities = search_case_law(planned_query)
    memo = synthesize_memo(question, authorities, deep_synthesis=deep_synthesis)
    langfuse.flush()
    return {"matter_id": matter_id, "memo": memo, "citations": [a["citation"] for a in authorities]}
