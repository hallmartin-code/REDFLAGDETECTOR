"""Anthropic Messages API call with schema-enforced output.

The response is forced through a tool definition whose input_schema is the
pydantic contract, so the model cannot return prose. A schema failure is retried
once; a second failure raises rather than being patched into shape, because a
payload we had to repair is a payload we cannot vouch for.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field

import anthropic
from pydantic import ValidationError

from ..config import Settings, get_settings
from ..models import ModelResponse
from .prompt import PromptPass, load_system_prompt

log = logging.getLogger(__name__)

TOOL_NAME = "submit_ic_review"

_RETRY_HINT = (
    "\n\nIMPORTANT: respond by calling the submit_ic_review tool, passing `company`, "
    "`verdict` and the other fields directly as its arguments. Return no prose."
)


class ModelCallError(RuntimeError):
    """The model could not be reached, or would not return a valid payload."""


@dataclass
class CallResult:
    response: ModelResponse
    raw_json: dict
    input_tokens: int = 0
    output_tokens: int = 0
    schema_retries: int = 0
    prompt_sha256: str = ""
    passes: int = 1
    pages_by_pass: dict[str, list[str]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


def _strictify(node: object) -> object:
    """Close every object in the schema so strict tool use can enforce it.

    Strict mode requires `additionalProperties: false` on each object. Pydantic
    does not emit it, so it is added here rather than hand-maintained in a
    second copy of the schema.
    """
    if isinstance(node, dict):
        out = {k: _strictify(v) for k, v in node.items()}
        if out.get("type") == "object" and "properties" in out:
            out.setdefault("additionalProperties", False)
        return out
    if isinstance(node, list):
        return [_strictify(v) for v in node]
    return node


def _tool_definition(*, strict: bool = False) -> dict:
    """The output contract as a tool.

    Strict mode is off by default and not merely unset: this schema is rich
    enough that the API refuses it with "the compiled grammar is too large".
    Enforcement therefore happens where it always did - pydantic validates the
    returned payload, and a failure is retried once in the tool protocol's own
    shape before the run is failed. The length limits are restated in the
    description because without strict mode the schema's maxLength is advisory.
    """
    schema = ModelResponse.model_json_schema()
    tool = {
        "name": TOOL_NAME,
        "description": (
            "Submit the completed investment committee review. Every finding must "
            "carry at least one verbatim quote with its source file and locator. "
            "Respect every length limit in the schema: `title` is at most 80 "
            "characters, `one_line` at most 160, and each evidence `quote` at "
            "most 240. Pass `company`, `verdict`, `findings`, `domain_assessments` "
            "and `disclosure_gaps` directly as the top-level arguments; do not nest "
            "them inside another object."
        ),
        "input_schema": _strictify(schema) if strict else schema,
    }
    if strict:
        tool["strict"] = True
    return tool


# Model families where the sampling parameters were removed from the API.
# Sending `temperature` to one of these is a 400, not a no-op.
_NO_SAMPLING_PREFIXES = (
    "claude-opus-5",
    "claude-opus-4-7",
    "claude-opus-4-8",
    "claude-sonnet-5",
    "claude-fable-5",
    "claude-mythos-5",
)


def _accepts_temperature(model_id: str) -> bool:
    return not model_id.startswith(_NO_SAMPLING_PREFIXES)


def _request_kwargs(model_id: str, settings: Settings) -> dict:
    """Request parameters, minus anything this model would reject.

    Determinism on the current generation comes from the fixed prompt assets and
    the deterministic post-processing, not from a temperature knob the API no
    longer exposes.
    """
    kwargs: dict = {
        "model": model_id,
        "max_tokens": settings.max_tokens,
        "output_config": {"effort": settings.effort},
    }
    if settings.temperature is not None and _accepts_temperature(model_id):
        kwargs["temperature"] = settings.temperature
    return kwargs


def _client(settings: Settings) -> anthropic.Anthropic:
    return anthropic.Anthropic(
        api_key=settings.require_api_key(),
        timeout=settings.request_timeout_s,
        max_retries=settings.max_retries,
    )


def _tool_use_block(message):
    for block in message.content:
        if getattr(block, "type", None) == "tool_use" and block.name == TOOL_NAME:
            return block
    return None


# Envelope keys the model has been observed to wrap the whole review in.
_ENVELOPE_KEYS = ("input", "review", "result", "response", "ic_review")


def _unwrap_envelope(payload: dict) -> tuple[dict, str | None]:
    """Strip a single-key transport envelope around the review object.

    The model sometimes returns {"input": {...the whole review...}}. Removing
    that wrapper is not patching the payload - no field is added, removed or
    altered, and the object inside is still validated against the schema in
    full. Content is never repaired; only the envelope is. The unwrap is
    recorded in the run metadata (`run.model_notes`) rather than passing
    silently. It is not a user warning: nothing about the review changed.
    """
    if (
        isinstance(payload, dict)
        and len(payload) == 1
        and next(iter(payload)) in _ENVELOPE_KEYS
        and isinstance(next(iter(payload.values())), dict)
    ):
        key = next(iter(payload))
        return payload[key], key
    return payload, None


def _extract_tool_input(message) -> dict:
    block = _tool_use_block(message)
    if block is not None:
        return block.input
    # The model answered in prose instead of calling the tool.
    text = " ".join(
        getattr(b, "text", "") for b in message.content if getattr(b, "type", None) == "text"
    )
    raise ModelCallError(
        "the model did not return the required tool call"
        + (f"; it said: {text[:300]}" if text.strip() else "")
    )


def call_model(
    passes: list[PromptPass],
    *,
    settings: Settings | None = None,
    model: str | None = None,
    system_prompt: str | None = None,
) -> CallResult:
    """Run the review. Multi-pass payloads are merged into one response."""
    settings = settings or get_settings()
    model_id = model or settings.model
    system = system_prompt or load_system_prompt()
    client = _client(settings)

    merged: ModelResponse | None = None
    raw_payloads: list[dict] = []
    total_in = total_out = 0
    total_retries = 0
    all_notes: list[str] = []
    pages_by_pass: dict[str, list[str]] = {}

    for p in passes:
        result = _call_once(client, model_id, system, p.text, settings)
        raw_payloads.append(result[1])
        total_in += result[2]
        total_out += result[3]
        total_retries += result[4]
        all_notes.extend(result[5])
        pages_by_pass[f"pass_{p.index}"] = p.pages
        merged = result[0] if merged is None else _merge(merged, result[0])

    if merged is None:
        raise ModelCallError("no passes were executed")

    digest = hashlib.sha256(
        (system + "\n".join(p.text for p in passes)).encode("utf-8")
    ).hexdigest()

    return CallResult(
        response=merged,
        raw_json=raw_payloads[0] if len(raw_payloads) == 1 else {"passes": raw_payloads},
        input_tokens=total_in,
        output_tokens=total_out,
        schema_retries=total_retries,
        prompt_sha256=digest,
        passes=len(passes),
        pages_by_pass=pages_by_pass,
        notes=all_notes,
    )


def _create(
    client: anthropic.Anthropic,
    kwargs: dict,
    system: str,
    tool: dict,
    messages: list[dict],
):
    """Issue the request, dropping parameters the model reports as unsupported.

    Model generations retire parameters (sampling controls went away on the
    Opus 5 generation). Rather than pin a model list as the only defence, a 400
    that names an unsupported parameter is retried once without it.
    """
    attempt_kwargs = dict(kwargs)
    for _ in range(3):
        try:
            return client.messages.create(
                system=system,
                tools=[tool],
                tool_choice={"type": "tool", "name": TOOL_NAME},
                messages=messages,
                **attempt_kwargs,
            )
        except anthropic.BadRequestError as exc:
            detail = str(exc)
            dropped = next(
                (
                    name
                    for name in ("temperature", "output_config", "top_p", "top_k")
                    if name in attempt_kwargs
                    and f"`{name}`" in detail
                    and ("deprecated" in detail or "not supported" in detail
                         or "unsupported" in detail)
                ),
                None,
            )
            if dropped is None:
                raise
            log.warning("model rejected `%s`; retrying without it", dropped)
            attempt_kwargs.pop(dropped)
    raise ModelCallError("could not build a request this model accepts")


def _call_once(
    client: anthropic.Anthropic,
    model_id: str,
    system: str,
    user_text: str,
    settings: Settings,
) -> tuple[ModelResponse, dict, int, int, int, list[str]]:
    tool = _tool_definition()
    messages = [{"role": "user", "content": user_text}]
    base_kwargs = _request_kwargs(model_id, settings)
    retries = 0
    notes: list[str] = []
    last_error: str = ""

    for attempt in (1, 2):
        try:
            message = _create(client, base_kwargs, system, tool, messages)
        except anthropic.APIError as exc:
            raise ModelCallError(f"Anthropic API call failed: {exc}") from exc

        in_tok = getattr(message.usage, "input_tokens", 0)
        out_tok = getattr(message.usage, "output_tokens", 0)

        try:
            payload = _extract_tool_input(message)
            payload, envelope = _unwrap_envelope(payload)
            if envelope:
                log.warning(
                    "model wrapped the review in a %r envelope; unwrapped before "
                    "validation (no content altered)",
                    envelope,
                )
                notes.append(f"payload arrived wrapped in a {envelope!r} key")
            parsed = ModelResponse.model_validate(payload)
            return parsed, payload, in_tok, out_tok, retries, notes
        except (ValidationError, ModelCallError) as exc:
            last_error = str(exc)
            log.warning("schema failure on attempt %d: %s", attempt, last_error[:500])
            if attempt == 2:
                break
            retries += 1
            # Reply in the tool protocol's own shape: the assistant's tool_use
            # block followed by a tool_result carrying the error. A synthetic
            # prose turn instead invites the model to hand back a differently
            # shaped object (it nested the whole review under an extra key).
            block = _tool_use_block(message)
            if block is None:
                messages = [{"role": "user", "content": user_text + _RETRY_HINT}]
            else:
                messages = [
                    {"role": "user", "content": user_text},
                    {"role": "assistant", "content": [block]},
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": block.id,
                                "is_error": True,
                                "content": (
                                    "Schema validation failed:\n\n"
                                    f"{last_error[:4000]}\n\n"
                                    "Call the tool again with the corrected object. "
                                    "Do not drop findings to make it validate and do "
                                    "not nest the object under another key - fix only "
                                    "what the error names. Every finding still needs "
                                    "at least one verbatim quote with its locator."
                                ),
                            }
                        ],
                    },
                ]

    raise ModelCallError(
        "the model returned a payload that failed schema validation twice; "
        f"last error: {last_error[:1000]}"
    )


def _merge(a: ModelResponse, b: ModelResponse) -> ModelResponse:
    """Combine multi-pass responses.

    Findings and gaps accumulate. For domain assessments a real finding beats
    'no material issue', which beats 'cannot assess' - a domain assessable in
    one pass is assessed, even if another pass lacked the document for it.
    """
    rank = {"findings": 2, "no_material_issue": 1, "cannot_assess": 0}
    by_domain = {e.domain: e for e in a.domain_assessments}
    for entry in b.domain_assessments:
        current = by_domain.get(entry.domain)
        if current is None or rank[entry.status] > rank[current.status]:
            by_domain[entry.domain] = entry

    seen_ids = {f.id for f in a.findings}
    findings = list(a.findings) + [f for f in b.findings if f.id not in seen_ids]

    seen_gaps = {g.item.casefold() for g in a.disclosure_gaps}
    gaps = list(a.disclosure_gaps) + [
        g for g in b.disclosure_gaps if g.item.casefold() not in seen_gaps
    ]

    # Company profile: keep the first non-null for each field.
    company = a.company.model_copy()
    for name, value in b.company.model_dump().items():
        if getattr(company, name, None) in (None, "", []) and value not in (None, "", []):
            setattr(company, name, value)

    # Verdict: the more cautious recommendation wins.
    order = {"pass": 0, "watch": 1, "advance_with_conditions": 2, "advance": 3}
    verdict = a.verdict if order[a.verdict.recommendation] <= order[b.verdict.recommendation] else b.verdict

    return ModelResponse(
        company=company,
        verdict=verdict,
        findings=findings,
        domain_assessments=list(by_domain.values()),
        disclosure_gaps=gaps,
    )


def dump_raw(payload: dict) -> str:
    return json.dumps(payload, indent=2, sort_keys=True)
