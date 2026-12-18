# Travel Concierge

Multi-step travel planning workflow built with LangGraph, Anthropic (`langchain-anthropic`), and Langfuse v4.

Each request runs:
1. `input_safety_guardrail` — standalone safety classification call
2. `concierge_agent` — main itinerary planner that invokes `consult_visa_specialist`
3. `visa_specialist_subagent` — dedicated transit and entry-visa compliance specialist with its own system prompt
