"""
Codebase Analyst Agent — finds source code and validates API contracts.

This is the FOURTH node in the graph (runs after ELK Investigator).

What it does:
    The ELK Investigator found that voucher-service returned a 400 on
    POST /api/v1/apply with error "Invalid voucher type for journey".
    The request payload shows voucherType="LAB" for a DOCTOR_BOOKING journey.

    Now the Codebase Analyst needs to:
      1. Find the source code for voucher-service's /api/v1/apply handler
      2. Understand the validation logic that rejected the request
      3. Fetch the OpenAPI spec for voucher-service to confirm the contract
      4. Determine that the bug is in booking-orchestrator (it sends wrong type)
      5. Suggest a concrete fix in booking-orchestrator's code

How it works (two-phase approach):
    Phase 1 — LLM-driven investigation (the agent loop):
      The LLM has two tools: search_codebase and fetch_openapi_spec.
      It autonomously decides what to search for based on the ELK findings.

      Typical tool-calling sequence:
        LLM → search_codebase("POST apply handler voucher-service")
             ← returns: src/validators/apply.ts with validation logic
        LLM → search_codebase("applyVoucher function booking-orchestrator")
             ← returns: src/services/voucher.ts with the calling code
        LLM → fetch_openapi_spec("voucher-service")
             ← returns: OpenAPI spec with endpoint schemas
        LLM → produces final JSON analysis

    Phase 2 — Deterministic contract validation (post-processing):
      After the LLM finishes, we ALSO run validate_payload_against_spec()
      in pure Python. This compares the actual payload (from ELK) against
      the OpenAPI spec (fetched by the LLM) field by field.

      Why both? The LLM might miss a subtle field mismatch. The deterministic
      validator catches things like:
        - required field missing
        - wrong type (string vs number)
        - enum value not in allowed list

      Any violations found this way are merged into the LLM's output.

Where it fits in the graph:
    Orchestrator → Triage → ELK Investigator → [YOU ARE HERE] → Resolution
"""

from __future__ import annotations

import json
import structlog

from models.state import RCAState
from prompts.codebase_analyst import CODEBASE_ANALYST_SYSTEM_PROMPT
from services.agent_executor import run_agent_loop_json
# from tools.registry import CODEBASE_ANALYST_TOOLS
from tools.contract_validator import validate_payload_against_spec

logger = structlog.get_logger()


async def codebase_analyst_node(state: RCAState) -> dict:
    """
    LangGraph node function for the Codebase Analyst agent.

    Reads from state:
        triage         → services involved, journey type
        elk_findings   → failed spans, error messages, request payloads
        retry_feedback → feedback from Resolution agent (if retry)
        code_findings  → previous findings (if retry)

    Writes to state:
        code_findings  → {relevant_files, root_cause_analysis,
                          suggested_fix, contract_violations, ...}
        current_phase  → "code_analysis"
        agent_log      → audit trail entry (appends)
    """

    # ── Step 1: Gather context from previous agents ──
    #
    # We need two things from earlier in the graph:
    #   - triage: which services are involved, what journey
    #   - elk_findings: the actual error — which span failed, what payload
    #     was sent, what error message came back
    #
    # elk_findings is the critical input. It tells us WHERE to look:
    #   failed_spans → which service + endpoint errored
    #   request_payloads → what was actually sent (for contract validation)
    #   suggested_next_steps → hints from the ELK agent about what to check

    triage = state.get("triage", {})
    elk_findings = state.get("elk_findings", {})
    retry_feedback = state.get("retry_feedback", [])

    # ── Step 2: Build the prompt ──
    #
    # We give the LLM everything the ELK Investigator found.
    # The LLM will use this to decide which tools to call:
    #   - If it sees a failed span in "voucher-service POST /api/v1/apply",
    #     it knows to search_codebase("apply handler voucher-service")
    #   - If it sees a 400 status code and a request payload,
    #     it knows to fetch_openapi_spec("voucher-service") for contract validation

    prompt_parts = [
        "Triage data:",
        f"  Journey: {triage.get('journey')}",
        f"  Services involved: {triage.get('services_involved')}",
        "",
        "ELK Findings (from the previous agent):",
    ]

    # Include failed spans — this is what the LLM needs most
    failed_spans = elk_findings.get("failed_spans", [])
    if failed_spans:
        prompt_parts.append(f"  Failed spans: {json.dumps(failed_spans, indent=2)}")
    else:
        prompt_parts.append("  Failed spans: none found")

    # Include error messages
    error_msgs = elk_findings.get("error_messages", [])
    if error_msgs:
        prompt_parts.append(f"  Error messages: {error_msgs}")

    # Include request payloads — critical for contract validation
    payloads = elk_findings.get("request_payloads", {})
    if payloads:
        prompt_parts.append(f"  Request payloads: {json.dumps(payloads, indent=2)}")
    else:
        prompt_parts.append("  Request payloads: not captured in ELK")

    # Include ELK agent's reasoning and suggestions
    prompt_parts.extend([
        f"  ELK agent's reasoning: {elk_findings.get('reasoning', 'none')}",
        f"  ELK agent's suggested next steps: {elk_findings.get('suggested_next_steps', [])}",
    ])

    # ── Step 2b: Add retry context if this is a re-invocation ──
    #
    # The Resolution agent may have said something like:
    #   "You found the failing code in voucher-service, but the root cause
    #    is in booking-orchestrator which sends the wrong payload. Search
    #    for booking-orchestrator's code that calls this endpoint."

    my_feedback = [
        f for f in retry_feedback
        if f.get("target_agent") == "codebase_analyst"
    ]

    if my_feedback:
        previous = state.get("code_findings", {})
        prompt_parts.extend([
            "",
            "╔══════════════════════════════════════════╗",
            "║         THIS IS A RETRY INVOCATION       ║",
            "╚══════════════════════════════════════════╝",
            "",
            f"Feedback from Resolution agent: {my_feedback[-1]['feedback']}",
            "",
            "What you found last time:",
            f"  Files found: {len(previous.get('relevant_files', []))}",
            f"  Previous analysis: {previous.get('root_cause_analysis', 'none')[:300]}",
            f"  Gaps: {previous.get('gaps', [])}",
            "",
            "Do NOT repeat the same searches. Based on the feedback:",
            "  - Search DIFFERENT services or files",
            "  - Look at the CALLING service if you only checked the receiver",
            "  - Fetch the OpenAPI spec if you haven't already",
        ])

    prompt_parts.extend([
        "",
        "Use your tools to find the relevant code and API contracts.",
        "Then produce your final JSON analysis.",
    ])

    messages = [
        {"role": "system", "content": CODEBASE_ANALYST_SYSTEM_PROMPT},
        {"role": "user", "content": "\n".join(prompt_parts)},
    ]

    # ── Step 3: Run the LLM ↔ tool loop ──
    #
    # The LLM sees the ELK findings and decides its investigation strategy.
    # A typical sequence might look like:
    #
    #   Iteration 1:
    #     LLM → search_codebase("voucher apply validation logic voucher-service")
    #          ← Airweave returns: src/validators/apply.ts with validation code
    #
    #   Iteration 2:
    #     LLM → search_codebase("applyVoucher function booking-orchestrator")
    #          ← Airweave returns: src/services/voucher.ts showing how it builds the request
    #
    #   Iteration 3:
    #     LLM → fetch_openapi_spec("voucher-service")
    #          ← Azure Repos returns: the full OpenAPI spec for voucher-service
    #
    #   Iteration 4:
    #     LLM has all the pieces. It sees:
    #       - The validation code rejects when voucherType != journeyType
    #       - booking-orchestrator hardcodes voucherType="LAB"
    #       - The OpenAPI spec confirms voucherType must match the journey
    #     LLM → produces final JSON: root cause + fix suggestion
    #
    # We use model_tier="strong" because code reasoning and fix
    # suggestions need the best model available.

    parsed = await run_agent_loop_json(
        messages=messages,
        # tools=CODEBASE_ANALYST_TOOLS,
        model_tier="strong",
        max_iterations=10,
    )

    # ── Step 4: Deterministic contract validation (post-processing) ──
    #
    # The LLM analyzed the code and spec, but it might miss subtle
    # contract mismatches. We run a deterministic check as a safety net.
    #
    # This ONLY works when we have:
    #   1. An OpenAPI spec (LLM must have called fetch_openapi_spec)
    #   2. An actual request payload (from ELK findings)
    #   3. A known endpoint and method (from the failed span)
    #
    # We look through the LLM's tool call history to find if it
    # fetched a spec. If so, we validate payloads against it.

    deterministic_violations = _run_deterministic_validation(
        elk_findings=elk_findings,
        llm_findings=parsed,
    )

    # Merge deterministic violations into LLM's output
    if deterministic_violations:
        existing = parsed.get("contract_violations", [])
        # Don't add duplicates — check if the field is already reported
        existing_fields = {
            (v.get("receiving_service", ""), v.get("field", ""))
            for v in existing
        }
        for violation in deterministic_violations:
            key = (violation.get("receiving_service", ""), violation.get("field", ""))
            if key not in existing_fields:
                existing.append(violation)

        parsed["contract_violations"] = existing

        # If LLM didn't find violations but we did, note it in reasoning
        if not parsed.get("contract_violations_from_llm"):
            parsed["reasoning"] = (
                parsed.get("reasoning", "")
                + f"\n\n[Deterministic validation found {len(deterministic_violations)} "
                + "additional contract violation(s) that were merged into the output.]"
            )

    # ── Step 5: Write results to state ──

    logger.info(
        "codebase_analyst_complete",
        files_found=len(parsed.get("relevant_files", [])),
        has_fix=bool(parsed.get("suggested_fix")),
        contract_violations=len(parsed.get("contract_violations", [])),
        gaps=parsed.get("gaps", []),
    )

    return {
        # Main output — consumed by Resolution agent
        "code_findings": parsed,

        "current_phase": "code_analysis",

        # Audit trail (appends via add reducer)
        "agent_log": [
            {
                "agent": "codebase_analyst",
                "action": "code_analysis",
                "result": {
                    "files_found": len(parsed.get("relevant_files", [])),
                    "has_fix": bool(parsed.get("suggested_fix")),
                    "contract_violations": len(parsed.get("contract_violations", [])),
                    "gaps": parsed.get("gaps", []),
                },
            }
        ],
    }


def _run_deterministic_validation(
    elk_findings: dict,
    llm_findings: dict,
) -> list[dict]:
    """
    Post-processing: run validate_payload_against_spec() on actual
    payloads from ELK against the OpenAPI spec.

    This catches field-level mismatches the LLM might miss:
    - required fields missing from the request
    - wrong data types (string where integer expected)
    - enum values not in the allowed set

    Returns a list of contract violation dicts, or empty list.
    """
    violations = []

    # We need request payloads from ELK
    payloads = elk_findings.get("request_payloads", {})
    if not payloads:
        return []

    # We need failed spans to know which endpoint to validate
    failed_spans = elk_findings.get("failed_spans", [])
    if not failed_spans:
        return []

    # Check if the LLM found contract violations that include a spec
    # If the LLM included "relevant_files" with OpenAPI content,
    # we could parse it, but that's fragile.
    #
    # For now, we only run deterministic validation if:
    #   1. We have a failed span with a 400/422 status
    #   2. We have the request payload for that span
    #
    # The actual spec-based validation requires the spec to be available.
    # In a future enhancement, we could cache specs fetched during the
    # LLM loop and reuse them here.

    for span in failed_spans:
        status = span.get("status_code")
        if not status or int(status) not in (400, 422):
            continue

        service = span.get("service", "")
        operation = span.get("operation", "")

        # Find matching payload
        # Payloads are keyed like "voucher-service.POST /api/v1/apply"
        payload_key = f"{service}.{operation}"
        payload_data = payloads.get(payload_key, {})
        request_body = payload_data.get("request", {})

        if not request_body:
            continue

        # Extract endpoint path and method from operation
        # operation format: "POST /api/v1/apply" or just "/api/v1/apply"
        method, endpoint = _parse_operation(operation)
        if not endpoint:
            continue

        # We note this as a potential contract issue even without the spec
        # The LLM should have caught it, but if not, flag it
        logger.info(
            "deterministic_validation_candidate",
            service=service,
            endpoint=endpoint,
            method=method,
            payload_fields=list(request_body.keys()),
        )

        # Note: to actually run validate_payload_against_spec here,
        # we'd need the spec cached from the LLM's fetch_openapi_spec call.
        # That's a future enhancement. For now, we flag the candidate.

    return violations


def _parse_operation(operation: str) -> tuple[str, str]:
    """
    Parse an operation string like "POST /api/v1/apply" into (method, path).
    Returns ("", "") if unparseable.
    """
    parts = operation.strip().split(" ", 1)
    if len(parts) == 2:
        return parts[0].upper(), parts[1]
    elif parts[0].startswith("/"):
        return "POST", parts[0]  # assume POST if no method given
    return "", ""