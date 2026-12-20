"""
Tier 1 Abstract Extraction, Auto-Sweep Engine & Tier 2 Full-Text Experimental
Extractor for Li-Scout (Tabs 1 & 2 Backend).

Architecture:
- Tab 1 (Tier 1): Compact JSON extraction using `google-genai` (Interactions API
  primary, with `models.generate_content` fallback), configurable 5/10/15 batching
  with automatic split-to-5 retry, proactive RPM pacing (~4.5 s), transient
  429/503 exponential backoff vs. hard daily RPD stop, budget guardrails, and
  atomic JSON checkpoints.
- Tab 2 (Tier 2): Verbatim-grounded full-text experimental parameter extraction
  from cleaned, table-aware manuscripts (`scouting/pdf_reader.py`) with strict
  Zero-Fabrication verification (dropping any ungrounded or numerically
  conflicting parameter) plus deterministic offline heuristic fallback.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

from models import (
    CellFormat,
    ExtractedExperimentalMetrics,
    LiteratureScoutEntry,
    PaperRecord,
    SearchQueryConfig,
    SweepCheckpoint,
    SweepStatus,
    TechTrack,
    Tier1AbstractExtraction,
    VerbatimEvidence,
    coerce_optional_float,
    coerce_optional_int,
    normalize_doi,
)
from scouting.domain_config import (
    ANODE_PATTERNS,
    BOTTLENECK_PATTERNS,
    CATHODE_PATTERNS,
    DEFAULT_BATCH_SIZE,
    DEFAULT_CHUNK_BATCHES,
    DEFAULT_MIN_ABSTRACT_CHARS,
    DEFAULT_MIN_REQUEST_INTERVAL_SEC,
    DEFAULT_TIER1_MODEL,
    DEFAULT_TIER2_MODEL,
    DEFAULT_TRANSIENT_BACKOFF_BASE_SEC,
    DEFAULT_TRANSIENT_BACKOFF_MAX_SEC,
    DEFAULT_TRANSIENT_MAX_RETRIES,
    ELECTROLYTE_TECH_PATTERNS,
    SCALE_SIGNAL_PATTERNS,
    SPLIT_RETRY_BATCH_SIZE,
    TIER1_BATCH_RESPONSE_SCHEMA,
    TIER1_SYSTEM_INSTRUCTION,
    TIER2_RESPONSE_SCHEMA,
    TIER2_SYSTEM_INSTRUCTION,
    build_tier1_batch_prompt,
    build_tier1_generation_config,
    build_tier2_extraction_prompt,
    normalize_batch_size,
)
from scouting.pdf_reader import ParsedPDFDocument, read_pdf, select_tier2_context
from scouting.search import normalize_paper_id, normalize_title_key

logger = logging.getLogger(__name__)


def _import_google_genai() -> Tuple[Any, Any]:
    """Lazily import `google.genai` and `google.genai.types` only when an LLM call is needed."""
    try:
        from google import genai as google_genai
        from google.genai import types as google_genai_types

        return google_genai, google_genai_types
    except ImportError:  # pragma: no cover - optional runtime dependency
        return None, None

_UNSET: Any = object()

_FENCE_BLOCK_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)\s*```", re.IGNORECASE)
_SCORE_FRACTION_RE = re.compile(r"^\s*([-+]?\d+(?:\.\d+)?)\s*/\s*10(?:\.0+)?\s*$")
_HARD_RPD_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:^|[\s_/:-])per[\s_-]?day\b", re.IGNORECASE),
    re.compile(r"\brpd\b", re.IGNORECASE),
    re.compile(r"\bdaily\s+(?:quota|limit|request|cap)\b", re.IGNORECASE),
    re.compile(r"requestsperday", re.IGNORECASE),
    re.compile(r"generaterequestsperday", re.IGNORECASE),
    re.compile(
        r"(?:free_tier_requests.*(?:per[\s_-]?day|daily|\brpd\b|_day\b|\bday\b)|"
        r"(?:per[\s_-]?day|daily|\brpd\b|_day\b|\bday\b).*free_tier_requests)",
        re.IGNORECASE | re.DOTALL,
    ),
    re.compile(r"quota_exhausted_daily", re.IGNORECASE),
    re.compile(r"exhausted\s+your\s+daily", re.IGNORECASE),
    re.compile(r"\blimit\s*[:=]\s*0(?:\.0+)?(?!(?:\.\d|\d))", re.IGNORECASE),
)
_INVALID_API_KEY_EXCEPTION_NAMES = frozenset(
    {
        "AuthenticationError",
        "PermissionDeniedError",
    }
)
_INVALID_API_KEY_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:^|\b(?:http|status|code|error)\s*[:=]?\s*)40[13]\b", re.IGNORECASE),
    re.compile(r"\b(?:401|403)\s*[:\-]", re.IGNORECASE),
    re.compile(r"\b401\b.*\b(?:unauthenticated|unauthorized|api\s*key|auth|invalid|credentials)\b", re.IGNORECASE | re.DOTALL),
    re.compile(r"\b403\b.*\b(?:forbidden|permission|denied|api\s*key|auth)\b", re.IGNORECASE | re.DOTALL),
    re.compile(r"\b(?:unauthenticated|unauthorized|permission[\s_]denied)\b", re.IGNORECASE),
    re.compile(
        r"\b(?:api[\s_]key[\s_](?:invalid|expired|not[\s_]?found|service[\s_]?blocked|"
        r"http[\s_]?referrer[\s_]?blocked|ip[\s_]?address[\s_]?blocked)|invalid[\s_]api[\s_]key)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:invalid\s+api\s+key|api\s+key\s+(?:is\s+|was\s+)?(?:not\s+valid|invalid|expired|"
        r"missing|revoked|not\s+found|unauthorized|rejected))\b",
        re.IGNORECASE,
    ),
    re.compile(r"\bplease\s+pass\s+a\s+valid\s+api\s+key\b", re.IGNORECASE),
    re.compile(r"\binvalid\s+(?:authentication\s+)?credentials\b", re.IGNORECASE),
    re.compile(r"""['"]?code['"]?\s*[:=]\s*['"]?(?:authentication|permission_denied)['"]?""", re.IGNORECASE),
    re.compile(r"\bauthentication\s*:", re.IGNORECASE),
    re.compile(r"\bunrestricted\s+(?:standard\s+)?(?:api\s+)?key\b", re.IGNORECASE),
    re.compile(r"\bx-goog-api-key\b", re.IGNORECASE),
    re.compile(r"\billegal\s+header\s+value\b", re.IGNORECASE),
)
_MODEL_NOT_FOUND_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:^|\b(?:http|status|code|error)\s*[:=]?\s*)404\b", re.IGNORECASE),
    re.compile(r"\b404\s*[:\-]", re.IGNORECASE),
    re.compile(r"\b404\b.*\b(?:not[\s_]?found|model|invalid|unknown)\b", re.IGNORECASE | re.DOTALL),
    re.compile(r"\bmodel(?:s/[^\s'\"]+)?\s+(?:is\s+)?not\s+found\b", re.IGNORECASE),
    re.compile(r"""['"]?code['"]?\s*[:=]\s*['"]?model_not_found['"]?""", re.IGNORECASE),
)
_FATAL_API_PATTERNS: Tuple[re.Pattern[str], ...] = (
    *_INVALID_API_KEY_PATTERNS,
    *_MODEL_NOT_FOUND_PATTERNS,
)
_GOOGLE_API_KEY_RE = re.compile(r"AIza[0-9A-Za-z_\-]{8,}")
_GOOGLE_AQ_API_KEY_RE = re.compile(r"(?<![0-9A-Za-z_\-])AQ\.[0-9A-Za-z_\-\.]{8,}")
_API_KEY_QUERY_PARAM_RE = re.compile(
    r"([?&](?:key|api_key|apikey)=)([^&\s'\"<>]+)",
    re.IGNORECASE,
)
_HTTP_500_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:^|\b(?:http|status|code|error)\s*[:=]?\s*)500\b", re.IGNORECASE),
    re.compile(r"\b500\s*(?:[:\-]|internal|server|error)\b", re.IGNORECASE),
    re.compile(r"\binternal\s+server\s+error\b", re.IGNORECASE),
    re.compile(r"\binternal_error\b", re.IGNORECASE),
    re.compile(r"\binternal\s+error\s+encountered\b", re.IGNORECASE),
    re.compile(r"\ban\s+internal\s+error\s+has\s+occurred\b", re.IGNORECASE),
    re.compile(r"""(?:['"]?status['"]?\s*[:=]\s*['"]?internal['"]?)""", re.IGNORECASE),
    re.compile(r"""(?:['"]?code['"]?\s*[:=]\s*['"]?internal['"]?)""", re.IGNORECASE),
)
_TRANSIENT_EXCEPTION_CLASS_NAMES = frozenset(
    {
        "ConnectError",
        "ConnectTimeout",
        "ReadTimeout",
        "WriteTimeout",
        "PoolTimeout",
        "ReadError",
        "WriteError",
        "RemoteProtocolError",
        "NetworkError",
        "ProxyError",
        "TimeoutException",
        "TransportError",
        "APIConnectionError",
        "APITimeoutError",
        "InternalServerError",
    }
)
_TRANSIENT_ERROR_TOKENS: Tuple[str, ...] = (
    "503",
    "502",
    "504",
    "bad gateway",
    "gateway timeout",
    "service unavailable",
    "unavailable",
    "overloaded",
    "high demand",
    "spikes in demand",
    "429",
    "too many requests",
    "rate limit",
    "rate_limit",
    "requests per minute",
    "resource_exhausted",
    "timeout",
    "timed out",
    "deadline exceeded",
    "deadline_exceeded",
    "temporarily",
    "connection reset",
    "connection aborted",
    "connection refused",
    "connection closed",
    "connection error",
    "connection broken",
    "connection timed out",
    "remote protocol error",
    "server disconnected",
    "peer closed connection",
    "broken pipe",
    "network is unreachable",
    "network error",
    "temporary failure in name resolution",
    "failed to establish a new connection",
    "unexpected eof",
    "eof occurred",
    "ssl error",
    "socket error",
    "interaction failed (status: failed)",
)
_RATE_OR_QUOTA_429_TOKENS: Tuple[str, ...] = (
    "429",
    "resource_exhausted",
    "too many requests",
    "quota",
)
_QUANTITATIVE_SENTENCE_RE = re.compile(
    r"(?:\d+(?:\.\d+)?\s*(?:%|mS\s*cm|mS/cm|mAh|Wh/kg|MPa|°?C|cycles?|hours?|h\b|V\b|µm|um))",
    re.IGNORECASE,
)


# =============================================================================
# Exceptions & Error Classification
# =============================================================================


class BatchParseError(ValueError):
    """Raised when an LLM Tier 1 batch payload fails JSON parsing or count/ID validation."""


class HardQuotaError(RuntimeError):
    """Raised when daily RPD quota exhaustion (or persistent 429) requires pausing the sweep."""


class FatalAPIError(RuntimeError):
    """Raised on non-retryable fatal Gemini API errors (401/403 auth/permission, 404 invalid model)."""


class ServiceOutageError(RuntimeError):
    """Raised when a Gemini server or network outage persists after transient retries are exhausted."""


class _BudgetReachedError(RuntimeError):
    """Internal control-flow signal when `max_llm_requests` budget is reached."""


def redact_api_keys(
    text: Optional[str],
    *,
    extra_secrets: Sequence[Optional[str]] = (),
) -> str:
    """
    Strip Google API key patterns (`AIza...`, `AQ....`), URL query key params, and any
    explicitly supplied secret strings from text before displaying, logging, or saving.
    """
    if not text:
        return ""
    cleaned = _GOOGLE_API_KEY_RE.sub("[REDACTED_API_KEY]", str(text))
    cleaned = _GOOGLE_AQ_API_KEY_RE.sub("[REDACTED_API_KEY]", cleaned)
    cleaned = _API_KEY_QUERY_PARAM_RE.sub(r"\1[REDACTED_API_KEY]", cleaned)
    for secret in extra_secrets:
        if secret and len(secret.strip()) >= 8:
            cleaned = cleaned.replace(secret.strip(), "[REDACTED_API_KEY]")
    return cleaned


def _append_unique_reason(
    reasons: List[str],
    reason: Optional[str],
    *,
    limit: int = 5,
    extra_secrets: Sequence[Optional[str]] = (),
) -> None:
    """Append a redacted, non-empty, deduplicated reason summary (preserving insertion order)."""
    cleaned = redact_api_keys(reason, extra_secrets=extra_secrets).strip()
    if not cleaned:
        return
    if cleaned not in reasons and len(reasons) < limit:
        reasons.append(cleaned)


def _extract_http_status_code(exc: BaseException) -> Optional[int]:
    for attr in ("code", "status_code"):
        val = getattr(exc, attr, None)
        if isinstance(val, int) and not isinstance(val, bool):
            return val
    return None


def _collect_exception_text(exc: BaseException) -> str:
    """Collect exception message plus structured SDK response/body fields for error classification."""
    parts: List[str] = []
    msg = str(exc).strip()
    if msg:
        parts.append(msg)
    for attr in ("body", "details", "response_json", "message"):
        val = getattr(exc, attr, None)
        if val:
            s = str(val).strip()
            if s and s not in parts:
                parts.append(s)
    return " | ".join(parts)


def is_invalid_api_key_error(exc: BaseException) -> bool:
    """Return True if an exception indicates an invalid, expired, or unauthorized Gemini API key."""
    if type(exc).__name__ in _INVALID_API_KEY_EXCEPTION_NAMES:
        return True
    status_code = _extract_http_status_code(exc)
    if status_code in (401, 403):
        return True
    msg = _collect_exception_text(exc)
    return any(pat.search(msg) for pat in _INVALID_API_KEY_PATTERNS)


def is_fatal_api_error(exc: BaseException) -> bool:
    """Return True if an exception indicates a non-retryable auth/invalid-key or 404 model error."""
    if isinstance(exc, FatalAPIError):
        return True
    if is_invalid_api_key_error(exc):
        return True
    if type(exc).__name__ == "NotFoundError":
        return True
    status_code = _extract_http_status_code(exc)
    if status_code == 404:
        return True
    msg = _collect_exception_text(exc)
    return any(pat.search(msg) for pat in _MODEL_NOT_FOUND_PATTERNS)


def _format_fatal_api_error(
    exc: BaseException,
    *,
    model_name: str = "",
    extra_secrets: Sequence[Optional[str]] = (),
) -> str:
    """Build a concise, plain-English, redacted user-facing error message for fatal API stops."""
    if isinstance(exc, FatalAPIError):
        return redact_api_keys(str(exc), extra_secrets=extra_secrets)
    status_code = _extract_http_status_code(exc)
    msg = redact_api_keys(_collect_exception_text(exc), extra_secrets=extra_secrets)
    msg_low = msg.lower()
    if is_invalid_api_key_error(exc):
        if (
            status_code == 403
            or type(exc).__name__ == "PermissionDeniedError"
            or re.search(r"\b403\b", msg)
            or any(tok in msg_low for tok in ("permission_denied", "permission denied", "forbidden"))
        ):
            return (
                "Your Gemini API key is not valid or not authorized for this request (403). "
                "Please check your key in the sidebar and try again."
            )
        if (
            status_code == 401
            or type(exc).__name__ == "AuthenticationError"
            or re.search(r"\b401\b", msg)
        ):
            return (
                "Your Gemini API key is not valid or not authorized (401). "
                "Please check your key in the sidebar and try again."
            )
        return (
            "Your Gemini API key is not valid. "
            "Please check your key in the sidebar and try again."
        )
    if (
        status_code == 404
        or type(exc).__name__ == "NotFoundError"
        or re.search(r"\b404\b", msg)
        or "not_found" in msg_low
        or "not found" in msg_low
    ):
        if model_name:
            return (
                f"Gemini model '{model_name}' was not found (404). "
                "Please select a supported Gemini model in the sidebar and try again."
            )
        return (
            "Gemini model was not found (404). "
            "Please select a supported Gemini model in the sidebar and try again."
        )
    short_msg = msg[:160] + ("..." if len(msg) > 160 else "")
    return f"Gemini API error: {short_msg}"


def _format_service_outage_error(
    exc: BaseException,
    *,
    attempts: int,
    extra_secrets: Sequence[Optional[str]] = (),
) -> str:
    """Build a clear plain-English redacted pause message for Gemini server/network outages."""
    if isinstance(exc, ServiceOutageError):
        return redact_api_keys(str(exc), extra_secrets=extra_secrets)
    status_code = _extract_http_status_code(exc)
    msg = redact_api_keys(str(exc).strip(), extra_secrets=extra_secrets)
    msg_low = msg.lower()
    tries_label = f"{attempts} attempt{'s' if attempts != 1 else ''}"

    if (
        isinstance(exc, TimeoutError)
        or type(exc).__name__ in ("ConnectTimeout", "ReadTimeout", "WriteTimeout", "PoolTimeout", "TimeoutException", "APITimeoutError")
        or status_code in (408, 504)
        or any(tok in msg_low for tok in ("504", "timeout", "timed out", "deadline exceeded", "deadline_exceeded", "gateway timeout"))
    ):
        return (
            f"Gemini took too long to respond (timeout) after {tries_label}. "
            "Completed papers are saved — click Start / Resume to try again, "
            "or score remaining papers with offline rules."
        )
    if (
        isinstance(exc, ConnectionError)
        or type(exc).__name__ in ("ConnectError", "ReadError", "WriteError", "RemoteProtocolError", "NetworkError", "ProxyError", "TransportError", "APIConnectionError")
        or any(
            tok in msg_low
            for tok in (
                "connection",
                "remote protocol error",
                "server disconnected",
                "peer closed",
                "broken pipe",
                "network",
                "name resolution",
                "unexpected eof",
                "eof occurred",
                "ssl error",
                "socket error",
            )
        )
    ):
        return (
            f"Connection to Gemini was interrupted after {tries_label}. "
            "Completed papers are saved — check your network and click Start / Resume, "
            "or score remaining papers with offline rules."
        )
    if (
        status_code == 500
        or type(exc).__name__ == "InternalServerError"
        or any(pat.search(msg) for pat in _HTTP_500_PATTERNS)
    ):
        return (
            f"Gemini had a temporary server error (500) after {tries_label}. "
            "Completed papers are saved — click Start / Resume to try again later, "
            "or score remaining papers with offline rules."
        )
    if status_code in (502, 503) or any(
        tok in msg_low for tok in ("503", "502", "unavailable", "overloaded", "high demand", "spikes in demand", "bad gateway")
    ):
        code_hint = "503" if (status_code == 503 or "503" in msg_low) else ("502" if (status_code == 502 or "502" in msg_low) else "service busy")
        return (
            f"Gemini servers were temporarily busy or unavailable ({code_hint}) after {tries_label}. "
            "Completed papers are saved — click Start / Resume to try again later, "
            "or score remaining papers with offline rules."
        )
    short_detail = msg[:140] + ("..." if len(msg) > 140 else "")
    detail_part = f" ({short_detail})" if short_detail else ""
    return (
        f"Gemini could not finish this batch{detail_part}. "
        "Completed papers are saved — click Start / Resume to try again later, "
        "or score remaining papers with offline rules."
    )


def _format_plain_fallback_reason(
    exc: BaseException,
    *,
    extra_secrets: Sequence[Optional[str]] = (),
) -> str:
    """Translate a single-paper parsing/validation failure into a plain-English redacted reason."""
    raw = redact_api_keys(str(exc).strip(), extra_secrets=extra_secrets)
    low = raw.lower()
    if "malformed json" in low or "jsondecodeerror" in low or "expecting value" in low:
        return "Gemini returned an unreadable response (invalid JSON) for this abstract."
    if "stopped before finishing" in low or "status: incomplete" in low or "status: cancelled" in low or "status: budget_exceeded" in low:
        return raw[:180] + ("..." if len(raw) > 180 else "")
    if "empty" in low or "no output text" in low:
        if "status:" in low or "gemini interaction" in low:
            return raw[:180] + ("..." if len(raw) > 180 else "")
        return "Gemini returned an empty response with no output text for this abstract."
    if "mismatch" in low or "could not be mapped" in low or "missing" in low or "duplicate" in low or "expected json" in low or "must contain" in low:
        return "Gemini's response did not match the expected paper format for this abstract."
    if not raw:
        return "Gemini could not score this abstract after retrying."
    return raw[:180] + ("..." if len(raw) > 180 else "")


def _inspect_empty_interaction(
    interaction: Any,
    *,
    extra_secrets: Sequence[Optional[str]] = (),
) -> Tuple[str, bool]:
    """
    Inspect `interaction.status` and `interaction.errors` when `output_text` is empty.
    Returns `(redacted_reason, is_api_failure)` where `is_api_failure=True` indicates
    an API/server error that should pass through fatal/quota/transient classification.
    """
    raw_status = getattr(interaction, "status", None)
    status = raw_status.strip().lower() if isinstance(raw_status, str) and raw_status.strip() else ""

    error_parts: List[str] = []
    raw_errors = getattr(interaction, "errors", None)
    if isinstance(raw_errors, (list, tuple)):
        for err_item in raw_errors:
            if isinstance(err_item, dict):
                code = err_item.get("code")
                message = err_item.get("message")
            else:
                code = getattr(err_item, "code", None)
                message = getattr(err_item, "message", None)
            code_str = code.strip() if isinstance(code, str) and code.strip() else ""
            msg_str = message.strip() if isinstance(message, str) and message.strip() else ""
            if code_str and msg_str:
                error_parts.append(f"{code_str}: {msg_str}")
            elif msg_str:
                error_parts.append(msg_str)
            elif code_str:
                error_parts.append(code_str)
    else:
        single_err = getattr(interaction, "error", None)
        if isinstance(single_err, str) and single_err.strip():
            error_parts.append(single_err.strip())
        elif isinstance(single_err, dict):
            code = single_err.get("code")
            message = single_err.get("message")
            code_str = code.strip() if isinstance(code, str) and code.strip() else ""
            msg_str = message.strip() if isinstance(message, str) and message.strip() else ""
            if code_str and msg_str:
                error_parts.append(f"{code_str}: {msg_str}")
            elif msg_str or code_str:
                error_parts.append(msg_str or code_str)
        elif single_err is not None:
            code = getattr(single_err, "code", None)
            message = getattr(single_err, "message", None)
            code_str = code.strip() if isinstance(code, str) and code.strip() else ""
            msg_str = message.strip() if isinstance(message, str) and message.strip() else ""
            if code_str and msg_str:
                error_parts.append(f"{code_str}: {msg_str}")
            elif msg_str or code_str:
                error_parts.append(msg_str or code_str)

    error_summary = redact_api_keys("; ".join(error_parts), extra_secrets=extra_secrets).strip()

    if error_summary:
        status_prefix = f"status: {status}" if status else "status: failed"
        combined = f"Gemini interaction error ({status_prefix}) — {error_summary}"
        probe_exc = RuntimeError(combined)
        is_api_err = (
            status == "failed"
            or is_fatal_api_error(probe_exc)
            or is_hard_quota_error(probe_exc)
            or is_transient_rate_error(probe_exc)
        )
        return combined, is_api_err

    if status == "failed":
        return "Gemini interaction failed (status: failed) with no output text.", True
    if status in ("incomplete", "cancelled", "budget_exceeded"):
        return f"Gemini stopped before finishing the response (status: {status}).", False
    if status:
        return f"Gemini returned an empty response with no output text (status: {status}).", False
    return "Gemini returned an empty response with no output text.", False


def _attach_calls_made(exc: BaseException, calls_made: int) -> BaseException:
    """Attach `calls_made` to an exception, wrapping in RuntimeError only if attributes are read-only."""
    try:
        setattr(exc, "calls_made", calls_made)
        return exc
    except Exception:
        wrapped = RuntimeError(str(exc))
        wrapped.calls_made = calls_made  # type: ignore[attr-defined]
        return wrapped


def _to_genai_response_schema(schema: Any) -> Any:
    """
    Convert JSON-Schema union types (e.g. `{"type": ["string", "null"]}`) into
    OpenAPI-style nullable schemas (`{"type": "string", "nullable": True}`) so
    `google.genai.types.GenerateContentConfig(response_schema=...)` validates cleanly.
    """
    if isinstance(schema, list):
        return [_to_genai_response_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    converted: Dict[str, Any] = {}
    for key, val in schema.items():
        if key == "type" and isinstance(val, list):
            non_null = [t for t in val if t != "null"]
            converted["type"] = non_null[0] if non_null else "string"
            if "null" in val:
                converted["nullable"] = True
        else:
            converted[key] = _to_genai_response_schema(val)
    return converted


def is_hard_quota_error(exc: BaseException) -> bool:
    """Return True if an exception indicates hard daily RPD quota exhaustion."""
    if isinstance(exc, HardQuotaError):
        return True
    msg = str(exc)
    return any(pat.search(msg) for pat in _HARD_RPD_PATTERNS)


def is_transient_rate_error(exc: BaseException) -> bool:
    """Return True if an exception indicates a retryable transient 429-RPM / 5xx / timeout / connection drop."""
    if is_fatal_api_error(exc) or is_hard_quota_error(exc):
        return False
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    if type(exc).__name__ in _TRANSIENT_EXCEPTION_CLASS_NAMES:
        return True
    status_code = _extract_http_status_code(exc)
    if status_code in (408, 429, 500, 502, 503, 504):
        return True
    msg = str(exc)
    if any(pat.search(msg) for pat in _HTTP_500_PATTERNS):
        return True
    msg_low = msg.lower()
    if any(tok in msg_low for tok in _TRANSIENT_ERROR_TOKENS):
        return True
    if re.search(r"\brpm\b", msg_low):
        return True
    return False


def _is_rate_or_quota_429(exc: BaseException) -> bool:
    msg_low = str(exc).lower()
    return any(tok in msg_low for tok in _RATE_OR_QUOTA_429_TOKENS)


# =============================================================================
# Proactive RPM Pacer
# =============================================================================


class RequestPacer:
    """
    Proactive request-interval pacer enforcing at least `min_interval_sec`
    between consecutive LLM request starts (default ~4.5 s -> ~13.3 RPM).
    """

    def __init__(
        self,
        min_interval_sec: float = DEFAULT_MIN_REQUEST_INTERVAL_SEC,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
        initial_last_request_ts: Optional[float] = None,
    ) -> None:
        if min_interval_sec < 0:
            raise ValueError("min_interval_sec must be non-negative")
        self.min_interval_sec = float(min_interval_sec)
        self._clock = clock
        self._sleeper = sleeper
        self._last_request_ts: Optional[float] = (
            float(initial_last_request_ts)
            if initial_last_request_ts is not None
            else None
        )

    @property
    def last_request_ts(self) -> Optional[float]:
        """Monotonic timestamp of the most recent request start (for cross-chunk persistence)."""
        return self._last_request_ts

    def wait(self) -> float:
        """Sleep only the remaining interval since the previous request start."""
        now = self._clock()
        slept = 0.0
        if self._last_request_ts is not None and self.min_interval_sec > 0.0:
            elapsed = now - self._last_request_ts
            if 0.0 <= elapsed < self.min_interval_sec:
                remaining = self.min_interval_sec - elapsed
                self._sleeper(remaining)
                slept = remaining
                now = self._clock()
        self._last_request_ts = now
        return slept

    def reset(self) -> None:
        """Clear pacing state."""
        self._last_request_ts = None


# =============================================================================
# Compact JSON Cleaning, Parsing & Serialization Helpers
# =============================================================================


def clean_llm_json_output(raw_response: str) -> str:
    """
    Extract clean JSON text from an LLM response by stripping Markdown code fences
    and any surrounding conversational prose.
    """
    if not raw_response or not raw_response.strip():
        return ""
    text = raw_response.strip()

    fence_match = _FENCE_BLOCK_RE.search(text)
    if fence_match:
        text = fence_match.group(1).strip()

    # If the response already starts with JSON container delimiters, validate/trim edges
    if text.startswith("{") or text.startswith("["):
        return text

    # Otherwise extract outermost JSON object or array span
    first_obj = text.find("{")
    first_arr = text.find("[")
    starts = [pos for pos in (first_obj, first_arr) if pos != -1]
    if not starts:
        return text
    start_pos = min(starts)
    open_ch = text[start_pos]
    close_ch = "}" if open_ch == "{" else "]"
    end_pos = text.rfind(close_ch)
    if end_pos != -1 and end_pos > start_pos:
        return text[start_pos : end_pos + 1].strip()
    return text[start_pos:].strip()


def _parse_and_clamp_score(raw_score: Any) -> float:
    """Coerce raw relevance score (including '9.2/10' strings) and clamp to [0.0, 10.0]."""
    if raw_score is None or raw_score == "":
        return 0.0
    if isinstance(raw_score, bool):
        return 0.0
    val: Optional[float]
    if isinstance(raw_score, (int, float)):
        val = float(raw_score)
    elif isinstance(raw_score, str):
        frac_match = _SCORE_FRACTION_RE.match(raw_score)
        if frac_match:
            val = float(frac_match.group(1))
        else:
            val = coerce_optional_float(raw_score)
    else:
        val = coerce_optional_float(raw_score)
    if val is None:
        return 0.0
    return round(max(0.0, min(10.0, val)), 2)


@dataclass
class Tier1BatchParseResult:
    """Parsed Tier 1 batch payload with ID-first matching and partial rescue details."""

    matched: Dict[int, Tier1AbstractExtraction] = field(default_factory=dict)
    missing_indices: List[int] = field(default_factory=list)
    issues: List[str] = field(default_factory=list)
    raw_item_count: int = 0

    @property
    def is_complete(self) -> bool:
        return not self.missing_indices and not self.issues


_SINGLE_ITEM_INDICATOR_KEYS = frozenset(
    {
        "paper_id",
        "paper_index",
        "relevance_score",
        "electrolyte_or_tech_class",
        "cathode_material",
        "anode_material",
        "target_bottleneck",
        "scale_signal",
        "headline_claim",
    }
)


def _build_tier1_extraction_from_entry(
    entry: Dict[str, Any],
    target_paper: PaperRecord,
    *,
    extraction_method: str,
) -> Optional[Tier1AbstractExtraction]:
    """Validate and construct a `Tier1AbstractExtraction` from one JSON item, or return None if corrupt."""
    has_score_key = "relevance_score" in entry and entry.get("relevance_score") is not None and entry.get("relevance_score") != ""
    try:
        extraction = Tier1AbstractExtraction(
            paper_id=target_paper.paper_id,
            electrolyte_or_tech_class=entry.get("electrolyte_or_tech_class"),
            cathode_material=entry.get("cathode_material"),
            anode_material=entry.get("anode_material"),
            target_bottleneck=entry.get("target_bottleneck"),
            scale_signal=entry.get("scale_signal"),
            headline_claim=entry.get("headline_claim"),
            relevance_score=_parse_and_clamp_score(entry.get("relevance_score")),
            extraction_method=extraction_method,
        )
    except Exception:
        return None
    if not has_score_key and not extraction.reported_fields():
        return None
    return extraction


def parse_tier1_batch_response_partial(
    raw_response: str,
    batch_papers: Sequence[PaperRecord],
    *,
    extraction_method: str = "gemini",
) -> Tier1BatchParseResult:
    """
    Parse a compact Tier 1 batch JSON response using ID-first matching and partial rescue.

    Matching order:
    1. Exact `paper_id` match (immune to 1-based `1..N` `paper_index` drift).
    2. Fallback to 0-based `paper_index` (with safe unambiguous 1..N normalization
       when `paper_id` is omitted across a full-count response).

    Keeps all valid matched items even if 1–2 items in the batch are omitted, duplicated,
    or corrupted so callers can retry only the missing papers.
    Raises `BatchParseError` only if the overall JSON payload is empty, malformed, or not
    a valid list/container.
    """
    cleaned = clean_llm_json_output(raw_response)
    if not cleaned:
        raise BatchParseError("Empty LLM response for Tier 1 batch.")
    try:
        payload = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise BatchParseError(f"Malformed JSON in Tier 1 batch response: {exc}") from exc

    expected_count = len(batch_papers)
    if isinstance(payload, list):
        raw_items = payload
    elif isinstance(payload, dict):
        raw_items = None
        for key in ("items", "papers", "results"):
            cand = payload.get(key)
            if isinstance(cand, list):
                raw_items = cand
                break
        if raw_items is None:
            if expected_count == 1 and any(k in payload for k in _SINGLE_ITEM_INDICATOR_KEYS):
                raw_items = [payload]
            else:
                raise BatchParseError(
                    "Tier 1 JSON object must contain an 'items', 'papers', or 'results' list."
                )
    else:
        raise BatchParseError(f"Expected JSON array or object, got {type(payload).__name__}.")

    id_to_index: Dict[str, int] = {p.paper_id.strip(): i for i, p in enumerate(batch_papers)}
    # Secondary unambiguous case-insensitive / OpenAlex short-ID lookup
    lower_id_counts: Dict[str, int] = {}
    lower_id_to_index: Dict[str, int] = {}
    for i, p in enumerate(batch_papers):
        low_pid = p.paper_id.strip().lower()
        lower_id_counts[low_pid] = lower_id_counts.get(low_pid, 0) + 1
        lower_id_to_index[low_pid] = i

    def _lookup_paper_id(raw_pid: Any) -> Optional[int]:
        if not isinstance(raw_pid, str):
            return None
        pid_clean = raw_pid.strip()
        if not pid_clean:
            return None
        if pid_clean in id_to_index:
            return id_to_index[pid_clean]
        # Handle URL-wrapped OpenAlex IDs such as "https://openalex.org/W1000" -> "W1000"
        if "/" in pid_clean:
            tail = pid_clean.rsplit("/", 1)[-1].strip()
            if tail in id_to_index:
                return id_to_index[tail]
            low_tail = tail.lower()
            if lower_id_counts.get(low_tail) == 1:
                return lower_id_to_index[low_tail]
        low_pid = pid_clean.lower()
        if lower_id_counts.get(low_pid) == 1:
            return lower_id_to_index[low_pid]
        return None

    mapped: Dict[int, Tier1AbstractExtraction] = {}
    issues: List[str] = []
    remaining_for_index_pass: List[Tuple[int, Dict[str, Any]]] = []

    # Pass 1: Match by exact paper_id first (prevents 1-based paper_index from corrupting mapping)
    for pos, entry in enumerate(raw_items):
        if not isinstance(entry, dict):
            issues.append(f"Item at position {pos} is not a JSON object.")
            continue

        id_idx = _lookup_paper_id(entry.get("paper_id"))
        if id_idx is not None:
            if id_idx in mapped:
                issues.append(f"Duplicate entry for paper_id={batch_papers[id_idx].paper_id}.")
                continue
            extraction = _build_tier1_extraction_from_entry(
                entry,
                batch_papers[id_idx],
                extraction_method=extraction_method,
            )
            if extraction is None:
                issues.append(f"Corrupted extraction item for paper_id={batch_papers[id_idx].paper_id}.")
                continue
            mapped[id_idx] = extraction
        else:
            remaining_for_index_pass.append((pos, entry))

    # Detect unambiguous 1-based indexing (1..N with 0 absent) when paper_id was omitted across all items
    index_offset = 0
    if not mapped and len(remaining_for_index_pass) == expected_count and expected_count > 0:
        parsed_indices: List[int] = []
        all_have_int_idx = True
        for _, entry in remaining_for_index_pass:
            raw_idx = entry.get("paper_index")
            if raw_idx is None or isinstance(raw_idx, bool):
                all_have_int_idx = False
                break
            try:
                parsed_indices.append(int(raw_idx))
            except (TypeError, ValueError):
                all_have_int_idx = False
                break
        if all_have_int_idx and set(parsed_indices) == set(range(1, expected_count + 1)):
            index_offset = 1

    # Pass 2: Fall back to 0-based paper_index for entries without a matched paper_id
    for pos, entry in remaining_for_index_pass:
        resolved_idx: Optional[int] = None
        raw_idx = entry.get("paper_index")
        if raw_idx is not None and not isinstance(raw_idx, bool):
            try:
                cand_idx = int(raw_idx) - index_offset
                if 0 <= cand_idx < expected_count:
                    resolved_idx = cand_idx
            except (TypeError, ValueError):
                resolved_idx = None

        if resolved_idx is None and expected_count == 1 and len(raw_items) == 1:
            raw_pid = entry.get("paper_id")
            if not (isinstance(raw_pid, str) and raw_pid.strip()):
                resolved_idx = 0

        if resolved_idx is None:
            issues.append(f"Item at position {pos} could not be mapped to any input paper.")
            continue
        if resolved_idx in mapped:
            issues.append(f"Duplicate entry for paper_index={resolved_idx}.")
            continue

        extraction = _build_tier1_extraction_from_entry(
            entry,
            batch_papers[resolved_idx],
            extraction_method=extraction_method,
        )
        if extraction is None:
            issues.append(f"Corrupted extraction item for paper_index={resolved_idx}.")
            continue
        mapped[resolved_idx] = extraction

    missing_indices = [i for i in range(expected_count) if i not in mapped]
    return Tier1BatchParseResult(
        matched=mapped,
        missing_indices=missing_indices,
        issues=issues,
        raw_item_count=len(raw_items),
    )


def parse_tier1_batch_response(
    raw_response: str,
    batch_papers: Sequence[PaperRecord],
    *,
    extraction_method: str = "gemini",
) -> List[Tier1AbstractExtraction]:
    """
    Parse and strictly validate a compact Tier 1 batch JSON response (ID-first matching).

    Raises `BatchParseError` if:
    - JSON is malformed
    - Payload is not a list or `{"items" | "papers" | "results": [...]}`
    - Any batch paper is missing, duplicated, corrupted, or unmapped (count/ID mismatch)
    """
    parsed = parse_tier1_batch_response_partial(
        raw_response,
        batch_papers,
        extraction_method=extraction_method,
    )
    expected_count = len(batch_papers)
    if parsed.raw_item_count != expected_count:
        raise BatchParseError(
            f"Tier 1 batch count mismatch: expected {expected_count} items, got {parsed.raw_item_count}."
        )
    if parsed.missing_indices:
        raise BatchParseError(
            f"Tier 1 batch coverage mismatch: missing paper indices {parsed.missing_indices}."
        )
    if parsed.issues:
        raise BatchParseError(f"Tier 1 batch mismatch: {'; '.join(parsed.issues)}")
    return [parsed.matched[i] for i in range(expected_count)]


def to_compact_extraction_dict(extraction: Tier1AbstractExtraction) -> Dict[str, Any]:
    """Serialize a Tier1AbstractExtraction omitting all None/unmentioned fields."""
    return extraction.model_dump(exclude_none=True)


# =============================================================================
# Offline Deterministic Heuristic Extractor (Zero-API-Key / Fallback)
# =============================================================================


def _first_pattern_match(text: str, patterns: Sequence[Tuple[str, str]]) -> Optional[str]:
    for label, pattern in patterns:
        if re.search(pattern, text, re.IGNORECASE):
            return label
    return None


def _multi_pattern_matches(
    text: str,
    patterns: Sequence[Tuple[str, str]],
    *,
    limit: int = 2,
) -> Optional[str]:
    hits: List[str] = []
    for label, pattern in patterns:
        if re.search(pattern, text, re.IGNORECASE):
            hits.append(label)
            if len(hits) >= limit:
                break
    return "; ".join(hits) if hits else None


def _select_headline_claim(abstract: Optional[str]) -> Optional[str]:
    if not abstract or not abstract.strip():
        return None
    sentences = [
        s.strip()
        for s in re.split(r"(?<=[.!?])\s+|\n+", abstract.strip())
        if len(s.strip()) >= 25
    ]
    if not sentences:
        text = abstract.strip()
        return text[:217].rstrip() + "..." if len(text) > 220 else text

    # Prefer the first sentence containing quantitative battery results
    best = next((s for s in sentences if _QUANTITATIVE_SENTENCE_RE.search(s)), sentences[-1])
    if len(best) > 220:
        best = best[:217].rstrip() + "..."
    return best


def extract_tier1_heuristic(
    paper: PaperRecord,
    *,
    topic: Optional[str] = None,
    extraction_method: str = "heuristic",
) -> Tier1AbstractExtraction:
    """
    Deterministic zero-API-key Tier 1 abstract extractor.
    Leaves any unmentioned fields as `None` (never outputs 'Not Reported').
    """
    combined = f"{paper.title}\n{paper.abstract or ''}".strip()

    tech_class = _first_pattern_match(combined, ELECTROLYTE_TECH_PATTERNS)
    cathode = _first_pattern_match(combined, CATHODE_PATTERNS)
    anode = _first_pattern_match(combined, ANODE_PATTERNS)
    bottleneck = _multi_pattern_matches(combined, BOTTLENECK_PATTERNS, limit=2)
    scale_signal = _first_pattern_match(combined, SCALE_SIGNAL_PATTERNS)
    headline_claim = _select_headline_claim(paper.abstract)

    # Deterministic relevance score (0.0 - 10.0)
    score = 1.5
    if tech_class:
        score += 2.2
    if cathode:
        score += 0.9
    if anode:
        score += 0.9
    if bottleneck:
        score += 1.2
    if scale_signal:
        score += 1.1 if "pouch" in scale_signal.lower() else 0.6
    if headline_claim and _QUANTITATIVE_SENTENCE_RE.search(headline_claim):
        score += 0.8

    if topic and topic.strip():
        topic_tokens = [
            tok for tok in re.findall(r"[a-z0-9]{3,}", topic.lower())
            if tok not in {"for", "and", "the", "with", "from", "based", "battery", "batteries"}
        ]
        if topic_tokens:
            combined_low = combined.lower()
            matched = sum(1 for tok in set(topic_tokens) if tok in combined_low)
            score += min(2.0, 2.0 * (matched / len(set(topic_tokens))))

    return Tier1AbstractExtraction(
        paper_id=paper.paper_id,
        electrolyte_or_tech_class=tech_class,
        cathode_material=cathode,
        anode_material=anode,
        target_bottleneck=bottleneck,
        scale_signal=scale_signal,
        headline_claim=headline_claim,
        relevance_score=round(min(10.0, max(0.0, score)), 2),
        extraction_method=extraction_method,
    )


# =============================================================================
# Sweep Checkpoint Save / Load & Resume Helpers
# =============================================================================


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _has_usable_abstract(paper: PaperRecord, min_abstract_chars: int = DEFAULT_MIN_ABSTRACT_CHARS) -> bool:
    return bool(paper.abstract and len(paper.abstract.strip()) >= min_abstract_chars)


def init_sweep_checkpoint(
    query: SearchQueryConfig,
    papers: Sequence[PaperRecord],
    *,
    next_cursor: Optional[str] = None,
    next_page: Optional[int] = None,
    pagination_per_page: Optional[int] = None,
    pagination_mode: Optional[str] = None,
    has_more_results: Optional[bool] = None,
    pagination_exhausted_reason: Optional[str] = None,
    source_api: str = "openalex",
    total_available: int = 0,
    min_abstract_chars: int = DEFAULT_MIN_ABSTRACT_CHARS,
) -> SweepCheckpoint:
    """
    Create a fresh `SweepCheckpoint` from Phase A fetched papers.
    Retains ALL papers (including empty-abstract papers) in `entries` so Tab 1
    Global Lab/PI Radar renders immediately at 0 LLM cost, while tracking
    `total_with_abstract` for Phase B LLM batching.
    """
    seen_ids: set[str] = set()
    entries: List[LiteratureScoutEntry] = []
    with_abs_count = 0

    for paper in papers:
        norm_id = normalize_paper_id(paper.paper_id) or paper.paper_id
        if norm_id in seen_ids:
            continue
        seen_ids.add(norm_id)
        entries.append(
            LiteratureScoutEntry(
                paper=paper,
                extraction=None,
                shortlisted=paper.shortlisted,
            )
        )
        if _has_usable_abstract(paper, min_abstract_chars):
            with_abs_count += 1

    return SweepCheckpoint(
        query=query,
        status=SweepStatus.IDLE,
        next_cursor=next_cursor,
        next_page=next_page,
        pagination_per_page=pagination_per_page,
        pagination_mode=pagination_mode,
        has_more_results=has_more_results,
        pagination_exhausted_reason=pagination_exhausted_reason,
        source_api=source_api,
        total_available=total_available,
        total_fetched=len(entries),
        total_with_abstract=with_abs_count,
        processed_paper_ids=[],
        llm_requests_used=0,
        entries=entries,
        last_error=None,
        updated_at=_utc_now_iso(),
    )


def get_pending_papers(
    checkpoint: SweepCheckpoint,
    *,
    min_abstract_chars: int = DEFAULT_MIN_ABSTRACT_CHARS,
) -> List[PaperRecord]:
    """Return unprocessed papers with usable abstracts still queued for Tier 1 extraction."""
    processed_set = set(checkpoint.processed_paper_ids)
    pending: List[PaperRecord] = []
    for entry in checkpoint.entries:
        if entry.paper.paper_id in processed_set or entry.extraction is not None:
            continue
        if _has_usable_abstract(entry.paper, min_abstract_chars):
            pending.append(entry.paper)
    return pending


def _sanitize_checkpoint_in_place(checkpoint: SweepCheckpoint) -> SweepCheckpoint:
    """Redact any API key strings from checkpoint errors/fallback reasons and sync summaries."""
    if checkpoint.last_error:
        checkpoint.last_error = redact_api_keys(checkpoint.last_error).strip() or None
    sanitized_reasons: List[str] = []
    for reason in checkpoint.fallback_reasons:
        _append_unique_reason(sanitized_reasons, reason)
    for entry in checkpoint.entries:
        if entry.extraction is not None and entry.extraction.fallback_reason:
            clean_reason = redact_api_keys(entry.extraction.fallback_reason).strip() or None
            entry.extraction.fallback_reason = clean_reason
            if clean_reason and entry.extraction.extraction_method == "heuristic_fallback":
                _append_unique_reason(sanitized_reasons, clean_reason)
    checkpoint.fallback_reasons = sanitized_reasons
    return checkpoint


def save_checkpoint_json(
    checkpoint: SweepCheckpoint,
    path: Optional[Union[str, Path]] = None,
) -> str:
    """
    Serialize a `SweepCheckpoint` to formatted UTF-8 JSON.
    Redacts any Google API key patterns before serializing and never writes credentials.
    If `path` is provided, writes atomically via a temporary sibling file.
    """
    checkpoint.updated_at = _utc_now_iso()
    _sanitize_checkpoint_in_place(checkpoint)
    payload = checkpoint.model_dump_json(indent=2)
    if path is not None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target.with_suffix(target.suffix + ".tmp")
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, target)
    return payload


def load_checkpoint_json(source: Union[str, bytes, Path]) -> SweepCheckpoint:
    """
    Load and validate a `SweepCheckpoint` from a file path, UTF-8 JSON string,
    or UTF-8 bytes (e.g., from Streamlit `st.file_uploader`).
    """
    try:
        if isinstance(source, Path):
            raw_text = source.read_text(encoding="utf-8")
        elif isinstance(source, bytes):
            raw_text = source.decode("utf-8")
        elif isinstance(source, str):
            stripped = source.strip()
            if not stripped.startswith("{") and Path(source).is_file():
                raw_text = Path(source).read_text(encoding="utf-8")
            else:
                raw_text = source
        else:
            raise TypeError(f"Unsupported checkpoint source type: {type(source).__name__}")

        loaded = SweepCheckpoint.model_validate_json(raw_text)
        return _sanitize_checkpoint_in_place(loaded)
    except Exception as exc:
        raise ValueError(f"Failed to load sweep checkpoint JSON: {redact_api_keys(str(exc))}") from exc


def resume_checkpoint(
    checkpoint: SweepCheckpoint,
    *,
    new_papers: Optional[Sequence[PaperRecord]] = None,
    next_cursor: Any = _UNSET,
    next_page: Any = _UNSET,
    pagination_per_page: Any = _UNSET,
    pagination_mode: Any = _UNSET,
    has_more_results: Any = _UNSET,
    pagination_exhausted_reason: Any = _UNSET,
    source_api: Any = _UNSET,
    total_available: Any = _UNSET,
    auto_start: bool = True,
    min_abstract_chars: int = DEFAULT_MIN_ABSTRACT_CHARS,
) -> SweepCheckpoint:
    """
    Prepare a saved/paused `SweepCheckpoint` for resumption or incremental Step 1 append.

    - Preserves all previously extracted entries, `Tier1AbstractExtraction` results,
      `processed_paper_ids`, `llm_requests_used`, `fallback_reasons`, and `shortlisted` flags.
    - Optionally merges and deduplicates `new_papers` across `paper_id`, normalized DOI,
      and normalized title.
    - Updates any explicitly supplied continuation metadata while preserving omitted fields.
    - When `auto_start=True` (default), sets status to `RUNNING` if pending abstracts remain,
      else `COMPLETED`. When `auto_start=False`, sets status to `PAUSED` (if prior papers were
      already screened) or `IDLE` (if none screened yet) when pending abstracts remain, or
      `COMPLETED` if none have usable abstracts.
    """
    resumed = checkpoint.model_copy(deep=True)
    existing_ids: set[str] = set()
    existing_dois: set[str] = set()
    existing_titles: set[str] = set()
    for entry in resumed.entries:
        pid = normalize_paper_id(entry.paper.paper_id)
        if pid:
            existing_ids.add(pid)
        doi = normalize_doi(entry.paper.doi)
        if doi:
            existing_dois.add(doi)
        title_key = normalize_title_key(entry.paper.title)
        if title_key:
            existing_titles.add(title_key)

    if new_papers:
        for paper in new_papers:
            pid = normalize_paper_id(paper.paper_id)
            doi = normalize_doi(paper.doi)
            title_key = normalize_title_key(paper.title)
            if (
                (pid and pid in existing_ids)
                or (doi and doi in existing_dois)
                or (title_key and title_key in existing_titles)
            ):
                continue
            if pid:
                existing_ids.add(pid)
            if doi:
                existing_dois.add(doi)
            if title_key:
                existing_titles.add(title_key)
            resumed.entries.append(
                LiteratureScoutEntry(
                    paper=paper,
                    extraction=None,
                    shortlisted=paper.shortlisted,
                )
            )

    if next_cursor is not _UNSET:
        resumed.next_cursor = next_cursor
    if next_page is not _UNSET:
        if next_page is not None:
            if isinstance(next_page, bool) or int(next_page) < 1:
                raise ValueError(f"next_page must be >= 1, got {next_page!r}")
            resumed.next_page = int(next_page)
        else:
            resumed.next_page = None
    if pagination_per_page is not _UNSET:
        if pagination_per_page is not None:
            if isinstance(pagination_per_page, bool) or not (1 <= int(pagination_per_page) <= 200):
                raise ValueError(
                    f"pagination_per_page must be between 1 and 200, got {pagination_per_page!r}"
                )
            resumed.pagination_per_page = int(pagination_per_page)
        else:
            resumed.pagination_per_page = None
    if pagination_mode is not _UNSET:
        resumed.pagination_mode = SweepCheckpoint._normalize_pagination_mode(pagination_mode)
    if has_more_results is not _UNSET:
        resumed.has_more_results = None if has_more_results is None else bool(has_more_results)
    if pagination_exhausted_reason is not _UNSET:
        resumed.pagination_exhausted_reason = SweepCheckpoint._normalize_exhausted_reason(
            pagination_exhausted_reason
        )
    if source_api is not _UNSET:
        resumed.source_api = SweepCheckpoint._normalize_source_api(source_api)
    if total_available is not _UNSET:
        parsed_total = SweepCheckpoint._parse_total_available(total_available)
        if isinstance(parsed_total, bool) or int(parsed_total) < 0:
            raise ValueError(f"total_available must be >= 0, got {total_available!r}")
        resumed.total_available = int(parsed_total)

    # Ensure processed_paper_ids stays synced with all entries holding extractions
    processed_ordered = list(dict.fromkeys(resumed.processed_paper_ids))
    processed_set = set(processed_ordered)
    for entry in resumed.entries:
        if entry.extraction is not None and entry.paper.paper_id not in processed_set:
            processed_ordered.append(entry.paper.paper_id)
            processed_set.add(entry.paper.paper_id)
    resumed.processed_paper_ids = processed_ordered

    resumed.total_fetched = len(resumed.entries)
    resumed.total_with_abstract = sum(
        1 for entry in resumed.entries if _has_usable_abstract(entry.paper, min_abstract_chars)
    )
    resumed.last_error = None
    _sanitize_checkpoint_in_place(resumed)
    remaining = get_pending_papers(resumed, min_abstract_chars=min_abstract_chars)
    if remaining:
        if auto_start:
            resumed.status = SweepStatus.RUNNING
        else:
            resumed.status = (
                SweepStatus.PAUSED if resumed.processed_paper_ids else SweepStatus.IDLE
            )
    else:
        resumed.status = SweepStatus.COMPLETED
    resumed.updated_at = _utc_now_iso()
    return resumed


def reset_fallback_papers_for_retry(
    checkpoint: SweepCheckpoint,
    *,
    min_abstract_chars: int = DEFAULT_MIN_ABSTRACT_CHARS,
) -> Tuple[SweepCheckpoint, int]:
    """
    Reset ONLY papers with `extraction_method == "heuristic_fallback"` back to pending
    so Gemini can re-score them without touching already-scored Gemini papers or shortlist flags.
    Returns `(updated_checkpoint, reset_count)`.
    """
    updated = checkpoint.model_copy(deep=True)
    reset_ids: set[str] = set()
    for entry in updated.entries:
        if (
            entry.extraction is not None
            and entry.extraction.extraction_method == "heuristic_fallback"
        ):
            entry.extraction = None
            reset_ids.add(entry.paper.paper_id)

    updated.processed_paper_ids = [
        pid for pid in updated.processed_paper_ids if pid not in reset_ids
    ]
    processed_set = set(updated.processed_paper_ids)
    for entry in updated.entries:
        if entry.extraction is not None and entry.paper.paper_id not in processed_set:
            updated.processed_paper_ids.append(entry.paper.paper_id)
            processed_set.add(entry.paper.paper_id)

    updated.fallback_reasons = []
    updated.last_error = None
    updated.total_fetched = len(updated.entries)
    updated.total_with_abstract = sum(
        1 for entry in updated.entries if _has_usable_abstract(entry.paper, min_abstract_chars)
    )
    remaining = get_pending_papers(updated, min_abstract_chars=min_abstract_chars)
    updated.status = SweepStatus.RUNNING if remaining else SweepStatus.COMPLETED
    updated.updated_at = _utc_now_iso()
    return updated, len(reset_ids)


def score_remaining_with_offline_rules(
    checkpoint: SweepCheckpoint,
    *,
    reason: str = "Scored with offline rules at user request while Gemini was paused.",
    min_abstract_chars: int = DEFAULT_MIN_ABSTRACT_CHARS,
) -> Tuple[SweepCheckpoint, int]:
    """
    Score all currently pending (unextracted) papers with usable abstracts using
    deterministic offline rules (`extraction_method="heuristic_fallback"` so they
    remain visibly tagged and eligible for one-click Gemini retry later).
    Returns `(updated_checkpoint, scored_count)`.
    """
    updated = checkpoint.model_copy(deep=True)
    entry_by_id: Dict[str, LiteratureScoutEntry] = {
        e.paper.paper_id: e for e in updated.entries
    }
    processed_set = set(updated.processed_paper_ids)
    pending = get_pending_papers(updated, min_abstract_chars=min_abstract_chars)
    clean_reason = redact_api_keys(reason).strip()
    topic = updated.query.keywords

    for paper in pending:
        ext = extract_tier1_heuristic(
            paper,
            topic=topic,
            extraction_method="heuristic_fallback",
        )
        ext.fallback_reason = clean_reason or None
        entry_by_id[paper.paper_id].extraction = ext
        if paper.paper_id not in processed_set:
            updated.processed_paper_ids.append(paper.paper_id)
            processed_set.add(paper.paper_id)

    if pending:
        _append_unique_reason(updated.fallback_reasons, clean_reason)
    updated.last_error = None
    updated.status = SweepStatus.COMPLETED
    updated.updated_at = _utc_now_iso()
    _sanitize_checkpoint_in_place(updated)
    return updated, len(pending)


# =============================================================================
# Extraction Result Container & Tier 1 Batch Extractor
# =============================================================================


@dataclass
class Tier1ExtractionResult:
    """Summary returned by `Tier1AbstractExtractor.extract_papers`."""

    extractions: Dict[str, Tier1AbstractExtraction] = field(default_factory=dict)
    status: SweepStatus = SweepStatus.COMPLETED
    llm_requests_used: int = 0
    split_retry_count: int = 0
    heuristic_fallback_count: int = 0
    skipped_empty_abstract_count: int = 0
    last_error: Optional[str] = None
    fallback_reasons: List[str] = field(default_factory=list)


def _next_retry_slice_size(batch_len: int) -> int:
    """Choose the next smaller sub-batch size along the retry ladder (>5 -> 5 -> 2 -> 1)."""
    if batch_len > SPLIT_RETRY_BATCH_SIZE:
        return SPLIT_RETRY_BATCH_SIZE
    if batch_len >= 4:
        return 2
    return 1


class Tier1AbstractExtractor:
    """
    High-throughput Tier 1 abstract triage engine with:
    - Configurable batch size (5 / 10 / 15, default 10)
    - ID-first response matching and partial batch rescue (retrying only missing papers)
    - Retry ladder (>5 -> 5 -> smaller slices -> single-paper) before individual fallback
    - Proactive RPM pacing (~4.5 s) persistable across Streamlit rerun chunks
    - Transient 429-RPM / 5xx / timeout / connection retries with bounded backoff
    - Clean `SweepStatus.PAUSED` on persistent server/network outage vs. `QUOTA_PAUSED` on RPD
      vs. `STOPPED` on fatal 401/403/404 API errors
    - Optional `max_llm_requests` budget and atomic JSON checkpoints
    """

    def __init__(
        self,
        *,
        api_key: Optional[str] = None,
        model_name: str = DEFAULT_TIER1_MODEL,
        batch_size: int = DEFAULT_BATCH_SIZE,
        min_request_interval_sec: float = DEFAULT_MIN_REQUEST_INTERVAL_SEC,
        max_transient_retries: int = DEFAULT_TRANSIENT_MAX_RETRIES,
        transient_backoff_base_sec: float = DEFAULT_TRANSIENT_BACKOFF_BASE_SEC,
        transient_backoff_max_sec: float = DEFAULT_TRANSIENT_BACKOFF_MAX_SEC,
        min_abstract_chars: int = DEFAULT_MIN_ABSTRACT_CHARS,
        initial_last_request_ts: Optional[float] = None,
        genai_client: Optional[Any] = None,
        llm_caller: Optional[Callable[[List[PaperRecord], str], str]] = None,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.model_name = model_name
        self.batch_size = normalize_batch_size(batch_size)
        self.max_transient_retries = max(0, int(max_transient_retries))
        self.transient_backoff_base_sec = max(0.0, float(transient_backoff_base_sec))
        self.transient_backoff_max_sec = max(
            float(transient_backoff_max_sec),
            self.transient_backoff_base_sec * 4.0,
        )
        self.min_abstract_chars = max(1, int(min_abstract_chars))
        self._clock = clock
        self._sleeper = sleeper
        self._pacer = RequestPacer(
            min_interval_sec=min_request_interval_sec,
            clock=clock,
            sleeper=sleeper,
            initial_last_request_ts=initial_last_request_ts,
        )
        self._llm_caller = llm_caller
        self._genai_client = genai_client
        self.api_key = api_key
        self._client_init_error: Optional[BaseException] = None

        if self._llm_caller is None and self._genai_client is None and self.api_key:
            google_genai, _ = _import_google_genai()
            if google_genai is not None:
                try:
                    self._genai_client = google_genai.Client(api_key=self.api_key)
                except Exception as exc:
                    logger.warning(
                        "Failed to initialize google-genai Client: %s",
                        redact_api_keys(str(exc), extra_secrets=(self.api_key,)),
                    )
                    self._genai_client = None
                    self._client_init_error = exc

        # Telemetry counters reset/accumulated per run
        self.last_split_retry_count: int = 0
        self.last_heuristic_fallback_count: int = 0
        self.last_fallback_reasons: List[str] = []

    @property
    def has_llm(self) -> bool:
        """True when a Gemini client, custom `llm_caller`, or explicit API key init error is configured."""
        return (
            self._llm_caller is not None
            or self._genai_client is not None
            or self._client_init_error is not None
        )

    @property
    def last_request_ts(self) -> Optional[float]:
        """Monotonic timestamp of the most recent request start (for cross-chunk pacing)."""
        return self._pacer.last_request_ts

    def _invoke_gemini_once(self, batch: List[PaperRecord], prompt: str) -> str:
        """Execute a single raw LLM request via injected caller or google-genai client."""
        if self._llm_caller is not None:
            return self._llm_caller(batch, prompt)

        if self._client_init_error is not None:
            raise self._client_init_error

        client = self._genai_client
        if client is None:
            raise RuntimeError("No Gemini client configured.")

        # Prefer modern google-genai Interactions API (v1 GA)
        if hasattr(client, "interactions") and hasattr(client.interactions, "create"):
            try:
                create_kwargs: Dict[str, Any] = {
                    "model": self.model_name,
                    "input": prompt,
                    "system_instruction": TIER1_SYSTEM_INSTRUCTION,
                    "response_mime_type": "application/json",
                    "response_format": TIER1_BATCH_RESPONSE_SCHEMA,
                    "store": False,
                }
                gen_cfg = build_tier1_generation_config(self.model_name)
                if gen_cfg:
                    create_kwargs["generation_config"] = gen_cfg
                interaction = client.interactions.create(**create_kwargs)
                output_text = getattr(interaction, "output_text", None)
                if isinstance(output_text, str) and output_text.strip():
                    return output_text
                # Defensive fallback if output_text helper wasn't populated on a mock/custom object
                steps = getattr(interaction, "steps", None) or []
                collected: List[str] = []
                for step in steps:
                    if getattr(step, "type", None) == "model_output":
                        for part in getattr(step, "content", None) or []:
                            txt = getattr(part, "text", None)
                            if isinstance(txt, str):
                                collected.append(txt)
                if collected:
                    return "\n".join(collected)
                # Empty response from Interactions call: inspect status & errors so the real
                # reason is captured without triggering an unpaced second generate_content call.
                reason, is_api_err = _inspect_empty_interaction(
                    interaction,
                    extra_secrets=(self.api_key,),
                )
                if is_api_err:
                    raise RuntimeError(reason)
                raise BatchParseError(reason)
            except Exception as inter_err:
                if (
                    isinstance(inter_err, BatchParseError)
                    or is_fatal_api_error(inter_err)
                    or is_hard_quota_error(inter_err)
                    or is_transient_rate_error(inter_err)
                ):
                    raise
                if not (hasattr(client, "models") and hasattr(client.models, "generate_content")):
                    raise
                logger.warning(
                    "Tier 1 Interactions API failed for model %s (%s); retrying via models.generate_content.",
                    self.model_name,
                    redact_api_keys(str(inter_err), extra_secrets=(self.api_key,)),
                )

        # Backwards-compatible fallback for google-genai >= 1.0 clients exposing models.generate_content
        if hasattr(client, "models") and hasattr(client.models, "generate_content"):
            _, google_genai_types = _import_google_genai()
            response_schema = _to_genai_response_schema(TIER1_BATCH_RESPONSE_SCHEMA)
            config: Any
            if google_genai_types is not None and hasattr(google_genai_types, "GenerateContentConfig"):
                config = google_genai_types.GenerateContentConfig(
                    system_instruction=TIER1_SYSTEM_INSTRUCTION,
                    response_mime_type="application/json",
                    response_schema=response_schema,
                )
            else:
                config = {
                    "system_instruction": TIER1_SYSTEM_INSTRUCTION,
                    "response_mime_type": "application/json",
                    "response_schema": response_schema,
                }
            response = client.models.generate_content(
                model=self.model_name,
                contents=prompt,
                config=config,
            )
            return getattr(response, "text", "") or ""

        raise RuntimeError("Configured genai_client exposes neither interactions.create nor models.generate_content.")

    def _call_with_pacing_and_retries(
        self,
        batch: List[PaperRecord],
        prompt: str,
        *,
        requests_used: int,
        max_llm_requests: Optional[int],
    ) -> Tuple[str, int]:
        """
        Issue an LLM call honoring proactive RPM pacing, `max_llm_requests` budget,
        transient 429-RPM / 5xx / timeout / connection bounded backoff, and immediate
        fatal (401/403/404) & hard-RPD detection.
        Returns `(raw_response_text, calls_made)`.
        """
        calls_made = 0
        for attempt in range(self.max_transient_retries + 1):
            if max_llm_requests is not None and (requests_used + calls_made) >= max_llm_requests:
                budget_err = _BudgetReachedError(
                    f"Reached max LLM request budget ({max_llm_requests})."
                )
                budget_err.calls_made = calls_made  # type: ignore[attr-defined]
                raise budget_err

            self._pacer.wait()
            calls_made += 1
            try:
                raw_text = self._invoke_gemini_once(batch, prompt)
                return raw_text, calls_made
            except Exception as exc:
                if is_fatal_api_error(exc):
                    fatal_err = FatalAPIError(
                        _format_fatal_api_error(
                            exc,
                            model_name=self.model_name,
                            extra_secrets=(self.api_key,),
                        )
                    )
                    fatal_err.calls_made = calls_made  # type: ignore[attr-defined]
                    raise fatal_err from exc

                if is_hard_quota_error(exc):
                    quota_err = HardQuotaError(
                        redact_api_keys(str(exc), extra_secrets=(self.api_key,))
                    )
                    quota_err.calls_made = calls_made  # type: ignore[attr-defined]
                    raise quota_err from exc

                if is_transient_rate_error(exc):
                    if attempt < self.max_transient_retries:
                        backoff = min(
                            self.transient_backoff_base_sec * (2 ** attempt),
                            self.transient_backoff_max_sec,
                        )
                        logger.warning(
                            "Transient Gemini error on attempt %d/%d (%s). Backing off %.1fs...",
                            attempt + 1,
                            self.max_transient_retries + 1,
                            redact_api_keys(str(exc), extra_secrets=(self.api_key,)),
                            backoff,
                        )
                        if backoff > 0.0:
                            self._sleeper(backoff)
                        continue
                    # Retries exhausted: persistent 429/RESOURCE_EXHAUSTED -> QUOTA_PAUSED
                    if _is_rate_or_quota_429(exc):
                        quota_err = HardQuotaError(
                            redact_api_keys(
                                f"Persistent 429 / quota exhaustion after {attempt + 1} attempts: {exc}",
                                extra_secrets=(self.api_key,),
                            )
                        )
                        quota_err.calls_made = calls_made  # type: ignore[attr-defined]
                        raise quota_err from exc
                    # Retries exhausted on 500/502/503/504/timeout/connection -> clean PAUSED outage
                    outage_err = ServiceOutageError(
                        _format_service_outage_error(
                            exc,
                            attempts=attempt + 1,
                            extra_secrets=(self.api_key,),
                        )
                    )
                    outage_err.calls_made = calls_made  # type: ignore[attr-defined]
                    raise outage_err from exc

                attached = _attach_calls_made(exc, calls_made)
                if attached is not exc:
                    raise attached from exc
                raise

        raise RuntimeError("Unexpected retry loop termination.")  # pragma: no cover

    def _retry_sub_batches(
        self,
        sub_batches: Sequence[List[PaperRecord]],
        *,
        batch_order: Sequence[PaperRecord],
        collected_by_id: Dict[str, Tier1AbstractExtraction],
        topic: Optional[str],
        track: Optional[TechTrack],
        requests_used: int,
        max_llm_requests: Optional[int],
        total_calls: int,
        split_retries: int,
        heuristic_fallbacks: int,
        reasons: List[str],
    ) -> Tuple[List[Tier1AbstractExtraction], int, int, int, bool, List[str]]:
        """Execute a sequence of smaller sub-batches while preserving rescued extractions on any stop."""
        for sub_batch in sub_batches:
            try:
                (
                    sub_ext,
                    sub_calls,
                    sub_splits,
                    sub_fb,
                    sub_budget_hit,
                    sub_reasons,
                ) = self._extract_single_batch_llm(
                    sub_batch,
                    topic=topic,
                    track=track,
                    requests_used=requests_used + total_calls,
                    max_llm_requests=max_llm_requests,
                    allow_split_retry=True,
                )
                total_calls += sub_calls
                split_retries += sub_splits
                heuristic_fallbacks += sub_fb
                for ext in sub_ext:
                    collected_by_id[ext.paper_id] = ext
                for r in sub_reasons:
                    _append_unique_reason(reasons, r, extra_secrets=(self.api_key,))
                if sub_budget_hit:
                    ordered = [
                        collected_by_id[p.paper_id]
                        for p in batch_order
                        if p.paper_id in collected_by_id
                    ]
                    return ordered, total_calls, split_retries, heuristic_fallbacks, True, reasons
            except (HardQuotaError, FatalAPIError, ServiceOutageError) as stop_err:
                for ext in getattr(stop_err, "partial_extractions", []) or []:
                    collected_by_id[ext.paper_id] = ext
                for r in getattr(stop_err, "fallback_reasons", []) or []:
                    _append_unique_reason(reasons, r, extra_secrets=(self.api_key,))
                sub_calls_made = getattr(stop_err, "calls_made", 0)
                ordered_partial = [
                    collected_by_id[p.paper_id]
                    for p in batch_order
                    if p.paper_id in collected_by_id
                ]
                err_cls = type(stop_err)
                wrapped = err_cls(redact_api_keys(str(stop_err), extra_secrets=(self.api_key,)))
                wrapped.partial_extractions = ordered_partial  # type: ignore[attr-defined]
                wrapped.calls_made = total_calls + sub_calls_made  # type: ignore[attr-defined]
                wrapped.fallback_reasons = list(reasons)  # type: ignore[attr-defined]
                raise wrapped from stop_err

        ordered_final = [
            collected_by_id[p.paper_id]
            for p in batch_order
            if p.paper_id in collected_by_id
        ]
        return ordered_final, total_calls, split_retries, heuristic_fallbacks, False, reasons

    def _extract_single_batch_llm(
        self,
        batch: List[PaperRecord],
        *,
        topic: Optional[str],
        track: Optional[TechTrack],
        requests_used: int,
        max_llm_requests: Optional[int],
        allow_split_retry: bool,
    ) -> Tuple[List[Tier1AbstractExtraction], int, int, int, bool, List[str]]:
        """
        Extract a single batch via LLM with:
        - ID-first matching and partial batch rescue (keeping valid items & retrying only missing ones)
        - Retry ladder (>5 -> 5 -> smaller slices -> single-paper) before individual fallback
        - Clean pause propagation on `ServiceOutageError`, `HardQuotaError`, and `FatalAPIError`

        Returns `(extractions, calls_made, split_retries, heuristic_fallbacks, budget_hit, fallback_reasons)`.
        """
        prompt = build_tier1_batch_prompt(batch, topic=topic, track=track)
        total_calls = 0
        split_retries = 0
        heuristic_fallbacks = 0
        reasons: List[str] = []

        try:
            raw_text, calls = self._call_with_pacing_and_retries(
                batch,
                prompt,
                requests_used=requests_used,
                max_llm_requests=max_llm_requests,
            )
            total_calls += calls
            parse_res = parse_tier1_batch_response_partial(
                raw_text,
                batch,
                extraction_method="gemini",
            )
            if not parse_res.missing_indices:
                return (
                    [parse_res.matched[i] for i in range(len(batch))],
                    total_calls,
                    split_retries,
                    heuristic_fallbacks,
                    False,
                    reasons,
                )

            # Partial batch rescue: keep all valid Gemini results and retry ONLY the missing papers
            if parse_res.matched and len(batch) > 1:
                collected_by_id: Dict[str, Tier1AbstractExtraction] = {
                    ext.paper_id: ext for ext in parse_res.matched.values()
                }
                missing_papers = [batch[i] for i in parse_res.missing_indices]
                logger.warning(
                    "Tier 1 partial batch rescue: kept %d/%d Gemini paper(s), retrying %d missing (%s).",
                    len(parse_res.matched),
                    len(batch),
                    len(missing_papers),
                    redact_api_keys("; ".join(parse_res.issues), extra_secrets=(self.api_key,)),
                )
                split_retries += 1
                if len(missing_papers) > SPLIT_RETRY_BATCH_SIZE:
                    sub_batches = [
                        missing_papers[start : start + SPLIT_RETRY_BATCH_SIZE]
                        for start in range(0, len(missing_papers), SPLIT_RETRY_BATCH_SIZE)
                    ]
                else:
                    sub_batches = [missing_papers]
                return self._retry_sub_batches(
                    sub_batches,
                    batch_order=batch,
                    collected_by_id=collected_by_id,
                    topic=topic,
                    track=track,
                    requests_used=requests_used,
                    max_llm_requests=max_llm_requests,
                    total_calls=total_calls,
                    split_retries=split_retries,
                    heuristic_fallbacks=heuristic_fallbacks,
                    reasons=reasons,
                )

            issue_detail = "; ".join(parse_res.issues) if parse_res.issues else (
                f"missing paper indices {parse_res.missing_indices}"
            )
            raise BatchParseError(f"Tier 1 batch coverage mismatch: {issue_detail}")
        except _BudgetReachedError as budget_err:
            total_calls += getattr(budget_err, "calls_made", 0)
            return [], total_calls, split_retries, heuristic_fallbacks, True, reasons
        except (HardQuotaError, FatalAPIError, ServiceOutageError):
            raise
        except BatchParseError as parse_err:
            total_calls += getattr(parse_err, "calls_made", 0)
            logger.warning(
                "Tier 1 batch parse/validation issue for %d paper(s) (%s).",
                len(batch),
                redact_api_keys(str(parse_err), extra_secrets=(self.api_key,)),
            )
            if allow_split_retry and len(batch) > 1:
                split_retries += 1
                slice_size = _next_retry_slice_size(len(batch))
                sub_batches = [
                    batch[start : start + slice_size]
                    for start in range(0, len(batch), slice_size)
                ]
                return self._retry_sub_batches(
                    sub_batches,
                    batch_order=batch,
                    collected_by_id={},
                    topic=topic,
                    track=track,
                    requests_used=requests_used,
                    max_llm_requests=max_llm_requests,
                    total_calls=total_calls,
                    split_retries=split_retries,
                    heuristic_fallbacks=heuristic_fallbacks,
                    reasons=reasons,
                )

            # Single stubborn paper (or split disabled) -> individual heuristic fallback with real reason
            plain_reason = _format_plain_fallback_reason(
                parse_err,
                extra_secrets=(self.api_key,),
            )
            fallbacks: List[Tier1AbstractExtraction] = []
            for paper in batch:
                fb = extract_tier1_heuristic(
                    paper,
                    topic=topic,
                    extraction_method="heuristic_fallback",
                )
                fb.fallback_reason = plain_reason
                fallbacks.append(fb)
            heuristic_fallbacks += len(fallbacks)
            _append_unique_reason(reasons, plain_reason, extra_secrets=(self.api_key,))
            return fallbacks, total_calls, split_retries, heuristic_fallbacks, False, reasons
        except Exception as err:
            # Unexpected non-parse service/SDK error: pause cleanly rather than silently falling back an entire batch
            err_calls = getattr(err, "calls_made", 0)
            logger.warning(
                "Unexpected Gemini service error for %d paper(s) (%s). Pausing sweep cleanly.",
                len(batch),
                redact_api_keys(str(err), extra_secrets=(self.api_key,)),
            )
            outage_err = ServiceOutageError(
                _format_service_outage_error(
                    err,
                    attempts=max(1, err_calls),
                    extra_secrets=(self.api_key,),
                )
            )
            outage_err.calls_made = total_calls + err_calls  # type: ignore[attr-defined]
            outage_err.partial_extractions = []  # type: ignore[attr-defined]
            outage_err.fallback_reasons = list(reasons)  # type: ignore[attr-defined]
            raise outage_err from err

    def run_sweep_chunk(
        self,
        checkpoint: SweepCheckpoint,
        *,
        max_batches: int = DEFAULT_CHUNK_BATCHES,
        track: Optional[TechTrack] = None,
        max_llm_requests: Optional[int] = None,
        stop_check: Optional[Callable[[], bool]] = None,
        progress_callback: Optional[Callable[[int, int, SweepCheckpoint], None]] = None,
        autosave_path: Optional[Union[str, Path]] = None,
    ) -> SweepCheckpoint:
        """
        Execute up to `max_batches` Tier 1 batches against `checkpoint` (chunked
        execution designed for live Streamlit `st.rerun()` loops).

        Mutates and returns `checkpoint` with updated `entries`, `processed_paper_ids`,
        `llm_requests_used`, `fallback_reasons`, `status`, and `updated_at`.
        """
        self.last_split_retry_count = 0
        self.last_heuristic_fallback_count = 0
        self.last_fallback_reasons = []

        budget_limit = (
            max_llm_requests
            if max_llm_requests is not None
            else checkpoint.query.max_llm_requests
        )
        effective_batch_size = self.batch_size
        if checkpoint.query.batch_size in (5, 10, 15):
            effective_batch_size = checkpoint.query.batch_size

        entry_by_id: Dict[str, LiteratureScoutEntry] = {
            e.paper.paper_id: e for e in checkpoint.entries
        }
        processed_set = set(checkpoint.processed_paper_ids)
        pending = get_pending_papers(checkpoint, min_abstract_chars=self.min_abstract_chars)

        if not pending:
            checkpoint.status = SweepStatus.COMPLETED
            checkpoint.updated_at = _utc_now_iso()
            if autosave_path is not None:
                save_checkpoint_json(checkpoint, path=autosave_path)
            return checkpoint

        checkpoint.status = SweepStatus.RUNNING
        checkpoint.last_error = None
        topic = checkpoint.query.keywords

        batches_done = 0
        cursor = 0
        total_eligible = checkpoint.total_with_abstract

        def _commit_partial_on_stop(stop_err: BaseException) -> None:
            partial_items: List[Tier1AbstractExtraction] = getattr(
                stop_err, "partial_extractions", []
            )
            extra_calls: int = getattr(stop_err, "calls_made", 0)
            if extra_calls:
                checkpoint.llm_requests_used += extra_calls
            for ext in partial_items:
                entry_by_id[ext.paper_id].extraction = ext
                if ext.paper_id not in processed_set:
                    checkpoint.processed_paper_ids.append(ext.paper_id)
                    processed_set.add(ext.paper_id)
                if ext.extraction_method == "heuristic_fallback":
                    self.last_heuristic_fallback_count += 1
                    if ext.fallback_reason:
                        _append_unique_reason(
                            checkpoint.fallback_reasons,
                            ext.fallback_reason,
                            extra_secrets=(self.api_key,),
                        )
                        _append_unique_reason(
                            self.last_fallback_reasons,
                            ext.fallback_reason,
                            extra_secrets=(self.api_key,),
                        )
            for reason in getattr(stop_err, "fallback_reasons", []) or []:
                _append_unique_reason(
                    checkpoint.fallback_reasons,
                    reason,
                    extra_secrets=(self.api_key,),
                )
                _append_unique_reason(
                    self.last_fallback_reasons,
                    reason,
                    extra_secrets=(self.api_key,),
                )

        while cursor < len(pending) and batches_done < max_batches:
            if stop_check is not None and stop_check():
                checkpoint.status = SweepStatus.STOPPED
                checkpoint.updated_at = _utc_now_iso()
                if autosave_path is not None:
                    save_checkpoint_json(checkpoint, path=autosave_path)
                return checkpoint

            batch = pending[cursor : cursor + effective_batch_size]
            cursor += len(batch)

            if not self.has_llm:
                batch_extractions = [
                    extract_tier1_heuristic(p, topic=topic, extraction_method="heuristic")
                    for p in batch
                ]
                for ext in batch_extractions:
                    entry_by_id[ext.paper_id].extraction = ext
                    if ext.paper_id not in processed_set:
                        checkpoint.processed_paper_ids.append(ext.paper_id)
                        processed_set.add(ext.paper_id)
                batches_done += 1
            else:
                try:
                    batch_extractions, calls, splits, fallbacks, budget_hit, batch_reasons = (
                        self._extract_single_batch_llm(
                            batch,
                            topic=topic,
                            track=track,
                            requests_used=checkpoint.llm_requests_used,
                            max_llm_requests=budget_limit,
                            allow_split_retry=True,
                        )
                    )
                    checkpoint.llm_requests_used += calls
                    self.last_split_retry_count += splits
                    self.last_heuristic_fallback_count += fallbacks

                    for r in batch_reasons:
                        _append_unique_reason(
                            checkpoint.fallback_reasons,
                            r,
                            extra_secrets=(self.api_key,),
                        )
                        _append_unique_reason(
                            self.last_fallback_reasons,
                            r,
                            extra_secrets=(self.api_key,),
                        )

                    for ext in batch_extractions:
                        entry_by_id[ext.paper_id].extraction = ext
                        if ext.paper_id not in processed_set:
                            checkpoint.processed_paper_ids.append(ext.paper_id)
                            processed_set.add(ext.paper_id)

                    if budget_hit:
                        checkpoint.status = SweepStatus.PAUSED
                        checkpoint.last_error = (
                            f"Max LLM request budget ({budget_limit}) reached; "
                            "progress saved for resume."
                        )
                        checkpoint.updated_at = _utc_now_iso()
                        if autosave_path is not None:
                            save_checkpoint_json(checkpoint, path=autosave_path)
                        return checkpoint

                    batches_done += 1
                except ServiceOutageError as outage_err:
                    _commit_partial_on_stop(outage_err)
                    checkpoint.status = SweepStatus.PAUSED
                    checkpoint.last_error = redact_api_keys(
                        str(outage_err),
                        extra_secrets=(self.api_key,),
                    )
                    checkpoint.updated_at = _utc_now_iso()
                    if autosave_path is not None:
                        save_checkpoint_json(checkpoint, path=autosave_path)
                    return checkpoint
                except HardQuotaError as quota_err:
                    _commit_partial_on_stop(quota_err)
                    checkpoint.status = SweepStatus.QUOTA_PAUSED
                    checkpoint.last_error = redact_api_keys(
                        str(quota_err),
                        extra_secrets=(self.api_key,),
                    )
                    checkpoint.updated_at = _utc_now_iso()
                    if autosave_path is not None:
                        save_checkpoint_json(checkpoint, path=autosave_path)
                    return checkpoint
                except FatalAPIError as fatal_err:
                    _commit_partial_on_stop(fatal_err)
                    checkpoint.status = SweepStatus.STOPPED
                    checkpoint.last_error = redact_api_keys(
                        str(fatal_err),
                        extra_secrets=(self.api_key,),
                    )
                    checkpoint.updated_at = _utc_now_iso()
                    if autosave_path is not None:
                        save_checkpoint_json(checkpoint, path=autosave_path)
                    return checkpoint

            checkpoint.updated_at = _utc_now_iso()
            if progress_callback is not None:
                try:
                    progress_callback(len(checkpoint.processed_paper_ids), total_eligible, checkpoint)
                except Exception as cb_err:
                    logger.warning(
                        "Progress callback error: %s",
                        redact_api_keys(str(cb_err), extra_secrets=(self.api_key,)),
                    )

        remaining = get_pending_papers(checkpoint, min_abstract_chars=self.min_abstract_chars)
        checkpoint.status = SweepStatus.RUNNING if remaining else SweepStatus.COMPLETED
        checkpoint.updated_at = _utc_now_iso()
        if autosave_path is not None:
            save_checkpoint_json(checkpoint, path=autosave_path)
        return checkpoint

    def extract_papers(
        self,
        papers: Sequence[PaperRecord],
        *,
        topic: Optional[str] = None,
        track: Optional[TechTrack] = None,
        max_llm_requests: Optional[int] = None,
        stop_check: Optional[Callable[[], bool]] = None,
        progress_callback: Optional[Callable[[int, int, SweepCheckpoint], None]] = None,
    ) -> Tier1ExtractionResult:
        """
        Convenience entry point that extracts Tier 1 metadata across a list of papers
        in a single run (skipping empty abstracts at 0 LLM cost).
        """
        query = SearchQueryConfig(
            keywords=(topic or "lithium-ion battery").strip() or "lithium-ion battery",
            batch_size=self.batch_size,
            max_llm_requests=max_llm_requests,
        )
        checkpoint = init_sweep_checkpoint(
            query,
            papers,
            min_abstract_chars=self.min_abstract_chars,
        )
        skipped_empty = checkpoint.total_fetched - checkpoint.total_with_abstract

        total_split_retries = 0
        total_heuristic_fallbacks = 0

        while True:
            checkpoint = self.run_sweep_chunk(
                checkpoint,
                max_batches=max(1, len(papers)),
                track=track,
                max_llm_requests=max_llm_requests,
                stop_check=stop_check,
                progress_callback=progress_callback,
            )
            total_split_retries += self.last_split_retry_count
            total_heuristic_fallbacks += self.last_heuristic_fallback_count
            if checkpoint.status != SweepStatus.RUNNING:
                break

        extractions = {
            entry.paper.paper_id: entry.extraction
            for entry in checkpoint.entries
            if entry.extraction is not None
        }
        return Tier1ExtractionResult(
            extractions=extractions,
            status=checkpoint.status,
            llm_requests_used=checkpoint.llm_requests_used,
            split_retry_count=total_split_retries,
            heuristic_fallback_count=total_heuristic_fallbacks,
            skipped_empty_abstract_count=skipped_empty,
            last_error=checkpoint.last_error,
            fallback_reasons=list(checkpoint.fallback_reasons),
        )


# =============================================================================
# Tier 2 Full-Text Verbatim Experimental Extraction (Tab 2 Backend)
# =============================================================================

_PAGE_MARKER_RE = re.compile(r"(?m)^\[Page\s+(\d+)\]\s*$")
_QUOTE_NUMBER_RE = re.compile(r"[-+]?\d+(?:\.\d+)?")

_SUPERSCRIPT_TO_ASCII = str.maketrans(
    {
        "\u2070": "0",
        "\u00b9": "1",
        "\u00b2": "2",
        "\u00b3": "3",
        "\u2074": "4",
        "\u2075": "5",
        "\u2076": "6",
        "\u2077": "7",
        "\u2078": "8",
        "\u2079": "9",
        "\u207b": "-",
        "\u207a": "+",
    }
)

_SUBSCRIPT_TO_ASCII = str.maketrans("₀₁₂₃₄₅₆₇₈₉", "0123456789")

_QUOTE_NUMERIC_TOKEN_RE = re.compile(
    r"(?<![A-Za-z])(?:"
    # 1) Mantissa × 10^exponent (Unicode superscript, caret, or signed ASCII exponent)
    r"(?P<sci_mant>(?:(?<!\d)[-+]?)?\d+(?:\.\d+)?)\s*(?:[\u00d7xX*·•⋅])\s*10\s*"
    r"(?:\^\s*(?P<sci_exp_caret>[-+]?\s*\d+)|(?P<sci_exp_sup>[⁻⁺]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+)|(?P<sci_exp_plain>[-+]\d+))"
    r"|"
    # 2) Bare power of 10 with explicit caret or Unicode superscript (never plain range '10-20')
    r"(?<!\d)10\s*(?:\^\s*(?P<pow_exp_caret>[-+]?\s*\d+)|(?P<pow_exp_sup>[⁻⁺]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+))"
    r"|"
    # 3) E-notation: 8.5e-4, 2.5E+3
    r"(?P<enot>(?:(?<!\d)[-+]?)?\d+(?:\.\d+)?[eE][-+]?\d+)(?![A-Za-z])"
    r"|"
    # 4) Plain decimal or integer (avoiding leading hyphen inside numeric ranges like 20-30)
    r"(?P<plain>(?:(?<!\d)[-+]?)?\d+(?:\.\d+)?)"
    r")"
)

_IMMEDIATE_UNIT_HEAD_RE = re.compile(
    r"^(?:"
    r"mA\s*h|A\s*h|"
    r"mS|uS|S[\s·•⋅]*(?:/\s*cm|cm)|"
    r"GPa|MPa|kPa|Pa|"
    r"m[Ll]|u[Ll]|L(?![A-Za-z])|"
    r"mm|cm|um|nm|"
    r"mg|kg|g(?![A-Za-z])|"
    r"wt\.?\s*%|%|°\s*C|℃|mV|V(?![A-Za-z])|cycles?"
    r")(?![A-Za-z])"
)

_U_MM = re.compile(r"(?<![A-Za-z])mm(?![A-Za-z\d⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺\^]|[-−][123])")
_U_CM = re.compile(r"(?<![A-Za-z])cm(?![A-Za-z\d⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺\^]|[-−][123])")
_U_UM = re.compile(r"(?<![A-Za-z])um(?![A-Za-z\d⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺\^]|[-−][123])")
_U_NM = re.compile(r"(?<![A-Za-z])nm(?![A-Za-z\d⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺\^]|[-−][123])")
_U_ML = re.compile(r"(?<![A-Za-z])m[Ll](?![A-Za-z])")
_U_KPA = re.compile(r"(?<![A-Za-z])[kK][Pp][aA](?![A-Za-z])")
_U_GPA = re.compile(r"(?<![A-Za-z])G[Pp][aA](?![A-Za-z])")
_U_PA = re.compile(r"(?<![A-Za-z])Pa(?![A-Za-z])")
_U_AH = re.compile(r"(?<![A-Za-z])[Aa]\s*h(?![A-Za-z])")
_U_S_PER_CM = re.compile(
    r"(?<![A-Za-z])[Ss][\s·•⋅]*(?:/\s*cm(?![A-Za-z])|cm\s*(?:[⁻−\-–]\s*|\^\s*[−\-–]?\s*)?[¹1](?![\d⁰¹²³⁴⁵⁶⁷⁸⁹]))"
)
_U_US_PER_CM = re.compile(
    r"(?<![A-Za-z])u[Ss][\s·•⋅]*(?:/\s*cm(?![A-Za-z])|cm\s*(?:[⁻−\-–]\s*|\^\s*[−\-–]?\s*)?[¹1](?![\d⁰¹²³⁴⁵⁶⁷⁸⁹]))"
)
_U_ML_PER_MAH = re.compile(
    r"(?<![A-Za-z])m[Ll][\s·•⋅]*(?:/\s*mA\s*h(?![A-Za-z])|mA\s*h\s*(?:[⁻−\-–]\s*|\^\s*[−\-–]?\s*)?[¹1](?![\d⁰¹²³⁴⁵⁶⁷⁸⁹]))",
    re.IGNORECASE,
)
_U_G_PER_MAH = re.compile(
    r"(?<![A-Za-z])g[\s·•⋅]*(?:/\s*mA\s*h(?![A-Za-z])|mA\s*h\s*(?:[⁻−\-–]\s*|\^\s*[−\-–]?\s*)?[¹1](?![\d⁰¹²³⁴⁵⁶⁷⁸⁹]))",
    re.IGNORECASE,
)
_U_MG_PER_AH = re.compile(
    r"(?<![A-Za-z])mg[\s·•⋅]*(?:/\s*A\s*h(?![A-Za-z])|A\s*h\s*(?:[⁻−\-–]\s*|\^\s*[−\-–]?\s*)?[¹1](?![\d⁰¹²³⁴⁵⁶⁷⁸⁹]))",
    re.IGNORECASE,
)
_U_KG_PER_M3 = re.compile(
    r"(?<![A-Za-z])kg[\s·•⋅]*(?:/\s*m\s*[³3]|m\s*(?:[⁻−\-–]\s*|\^\s*[−\-–]?\s*)?[³3](?![\d⁰¹²³⁴⁵⁶⁷⁸⁹]))",
    re.IGNORECASE,
)

# Field-appropriate SI conversions (source quote unit -> target schema field unit)
_FIELD_UNIT_CONVERSIONS: Dict[str, Tuple[Tuple[re.Pattern[str], float], ...]] = {
    "cell_capacity_mAh": ((_U_AH, 1000.0),),
    "ionic_conductivity_mS_cm": ((_U_S_PER_CM, 1000.0), (_U_US_PER_CM, 1e-3)),
    "li_foil_thickness_um": ((_U_MM, 1000.0), (_U_CM, 10000.0), (_U_NM, 1e-3)),
    "electrolyte_separator_thickness_um": ((_U_MM, 1000.0), (_U_CM, 10000.0), (_U_NM, 1e-3)),
    "electrolyte_volume_uL": ((_U_ML, 1000.0),),
    "reported_ec_ratio_uL_mAh": ((_U_ML_PER_MAH, 1000.0),),
    "reported_ec_ratio_g_Ah": ((_U_G_PER_MAH, 1000.0), (_U_MG_PER_AH, 1e-3)),
    "stack_pressure_MPa": ((_U_KPA, 1e-3), (_U_GPA, 1000.0), (_U_PA, 1e-6)),
    "electrode_diameter_mm": ((_U_CM, 10.0), (_U_UM, 1e-3)),
    "electrolyte_density_g_mL": ((_U_KG_PER_M3, 1e-3),),
}

_TIER2_STRICTLY_POSITIVE_FLOAT_FIELDS: Tuple[str, ...] = (
    "electrode_diameter_mm",
    "electrolyte_density_g_mL",
)

_TIER2_GROUNDED_NUMERIC_FIELDS: Tuple[str, ...] = (
    "areal_loading_mAh_cm2",
    "cathode_active_mass_loading_mg_cm2",
    "electrode_diameter_mm",
    "reported_np_ratio",
    "li_foil_thickness_um",
    "reported_ec_ratio_g_Ah",
    "reported_ec_ratio_uL_mAh",
    "electrolyte_volume_uL",
    "electrolyte_density_g_mL",
    "liquid_plasticizer_wt_pct",
    "stack_pressure_MPa",
    "electrolyte_separator_thickness_um",
    "operating_temp_C",
    "cold_test_temp_C",
    "cell_capacity_mAh",
    "cycle_life_count",
    "capacity_retention_pct",
    "coulombic_efficiency_pct",
    "ionic_conductivity_mS_cm",
)

_TIER2_FIELD_ALIASES: Dict[str, str] = {
    "areal_loading": "areal_loading_mAh_cm2",
    "cathode_areal_loading": "areal_loading_mAh_cm2",
    "mass_loading": "cathode_active_mass_loading_mg_cm2",
    "cathode_mass_loading": "cathode_active_mass_loading_mg_cm2",
    "diameter": "electrode_diameter_mm",
    "np_ratio": "reported_np_ratio",
    "n_p_ratio": "reported_np_ratio",
    "li_thickness": "li_foil_thickness_um",
    "li_foil_thickness": "li_foil_thickness_um",
    "ec_ratio": "reported_ec_ratio_g_Ah",
    "ec_ratio_g_ah": "reported_ec_ratio_g_Ah",
    "ec_ratio_ul_mah": "reported_ec_ratio_uL_mAh",
    "electrolyte_volume": "electrolyte_volume_uL",
    "electrolyte_density": "electrolyte_density_g_mL",
    "liquid_plasticizer": "liquid_plasticizer_wt_pct",
    "plasticizer": "liquid_plasticizer_wt_pct",
    "stack_pressure": "stack_pressure_MPa",
    "separator_thickness": "electrolyte_separator_thickness_um",
    "electrolyte_thickness": "electrolyte_separator_thickness_um",
    "operating_temp": "operating_temp_C",
    "operating_temperature": "operating_temp_C",
    "cold_test_temp": "cold_test_temp_C",
    "cell_capacity": "cell_capacity_mAh",
    "cycle_life": "cycle_life_count",
    "capacity_retention": "capacity_retention_pct",
    "coulombic_efficiency": "coulombic_efficiency_pct",
    "ionic_conductivity": "ionic_conductivity_mS_cm",
}

_SYNTHESIS_TEMP_CONTEXT_RE = re.compile(
    r"\b(?:dried|drying|calcined|sintered|annealed|heated|heating|cured|curing|"
    r"polymerized|polymerization|stirred|evaporated|ball[- ]?milled|vacuum\s+oven|"
    r"thermal\s+treatment|decomposition|tga|dsc)\b",
    re.IGNORECASE,
)

_NON_ELECTRODE_DIAMETER_RE = re.compile(
    r"\b(?:glass|bottle|vial|beaker|flask|reactor|autoclave|tube|furnace|crucible|"
    r"syringe|needle|capillary|ball[- ]?mill\w*|milling\s+balls?|zirconia\s+balls?|"
    r"bead|agate|mortar|stir\s*bar|nozzle|pore|particle|nanoparticle|fiber|fibre|"
    r"wire|nanowire|rod|sphere|droplet)\b",
    re.IGNORECASE,
)

_NON_ELECTROLYTE_DENSITY_EXPLICIT_RE = re.compile(
    r"\b(?:compacted|compaction|tap(?:ped)?|calender(?:ed|ing)?|pellet(?:s|iz\w*)?|"
    r"powder|true\s+density|bulk\s+density|theoretical\s+density|crystallographic\s+density|"
    r"(?:cathode|anode|electrode|active\s+material)(?:\s+[a-z0-9\-]+){0,2}\s+density|"
    r"density\s+of\s+(?:the\s+)?(?:cathode|anode|electrode|active\s+material|pellet|powder))\b",
    re.IGNORECASE,
)

_NON_ELECTROLYTE_DENSITY_STRICT_RE = re.compile(
    r"\b(?:compacted|compaction|tap(?:ped)?|calender(?:ed|ing)?|pellet(?:s|iz\w*)?|"
    r"cathode|anode|electrode|active\s+material|powder|true\s+density|bulk\s+density|"
    r"theoretical\s+density|crystallographic\s+density)\b",
    re.IGNORECASE,
)

_FABRICATION_PRESSURE_CONTEXT_RE = re.compile(
    r"\b(?:pellet(?:s|iz\w*)?|cold[- ]?press\w*|hot[- ]?press\w*|isostatic|"
    r"calender\w*|sinter\w*|densif\w*|compact\w*|ball[- ]?mill\w*|"
    r"mold(?:ed|ing)?|mould(?:ed|ing)?|tablet|hydraulic\s+press|die\s+press|"
    r"(?:pressing|fabrication|molding|moulding|forming)\s+pressure|"
    r"(?:press|compress)(?:ed|ing|ion)\s+(?:at|under|into|to))\b",
    re.IGNORECASE,
)

# Shared publisher-grade Unicode / ASCII unit regex fragments for Tier 2 heuristics
_EXP_NEG1 = r"(?:[⁻−\-–]\s*|\^\s*[−\-–]?\s*)?[¹1](?![\d⁰¹²³⁴⁵⁶⁷⁸⁹])"
_EXP_NEG2 = r"(?:[⁻−\-–]\s*|\^\s*[−\-–]?\s*)?[²2](?![\d⁰¹²³⁴⁵⁶⁷⁸⁹])"
_EXP_NEG3 = r"(?:[⁻−\-–]\s*|\^\s*[−\-–]?\s*)?[³3](?![\d⁰¹²³⁴⁵⁶⁷⁸⁹])"
_UNIT_PER_CM2 = rf"(?:/\s*cm\s*[²2](?![\d⁰¹²³⁴⁵⁶⁷⁸⁹])|cm\s*{_EXP_NEG2})"
_UNIT_PER_CM1 = rf"(?:/\s*cm(?![A-Za-z])|cm\s*{_EXP_NEG1})"
_UNIT_PER_CM3 = rf"(?:/\s*cm\s*[³3](?![\d⁰¹²³⁴⁵⁶⁷⁸⁹])|cm\s*{_EXP_NEG3})"
_UNIT_PER_AH = rf"(?:/\s*A\s*h(?![A-Za-z])|A\s*h\s*{_EXP_NEG1})"
_UNIT_PER_MAH = rf"(?:/\s*mA\s*h(?![A-Za-z])|mA\s*h\s*{_EXP_NEG1})"
_UNIT_PER_ML = rf"(?:/\s*mL(?![A-Za-z])|mL\s*{_EXP_NEG1})"
_UNIT_DEG_C = r"(?:°\s*C(?![A-Za-z])|℃(?![A-Za-z]))"
_UNIT_OPT_DEG_C = r"(?:°?\s*C\b|℃(?![A-Za-z]))"


class Tier2ParseError(ValueError):
    """Raised when an LLM Tier 2 full-text extraction payload fails JSON parsing."""


def _normalize_for_quote_match(text: str) -> str:
    """Normalize whitespace, dashes, micro signs, Celsius glyphs, superscripts, and subscripts for verbatim quote verification."""
    if not text:
        return ""
    s = text.lower()
    s = s.replace("\u2103", " °c")  # ℃ -> °c
    s = re.sub(r"\s*°\s*c(?![a-z])", " °c", s)
    s = s.replace("\u03bc", "u").replace("\u00b5", "u")  # μ / µ -> u
    s = s.replace("\u2212", "-").replace("\u2013", "-").replace("\u2014", "-")
    s = s.translate(_SUPERSCRIPT_TO_ASCII).translate(_SUBSCRIPT_TO_ASCII)
    s = re.sub(r"(?<=\d)\s*[\u00d7x]\s*(?=\d)", " x ", s)
    s = re.sub(r"\^\s*([-+]?\d+)", r"\1", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def verify_verbatim_quote(quote: str, source_text: str) -> bool:
    """
    Verify that `quote` genuinely appears verbatim in `source_text` (allowing
    harmless PDF whitespace, line-wrap, unicode-dash, ℃/°C, superscript, and µ/μ/u normalization).
    """
    if not quote or not source_text:
        return False
    cleaned_quote = quote.strip().strip("\"'“”‘’").strip()
    if cleaned_quote.startswith("..."):
        cleaned_quote = cleaned_quote[3:].strip()
    if cleaned_quote.endswith("..."):
        cleaned_quote = cleaned_quote[:-3].strip()
    norm_quote = _normalize_for_quote_match(cleaned_quote)
    if len(norm_quote) < 3:
        return False
    norm_source = _normalize_for_quote_match(source_text)
    return norm_quote in norm_source


def _preprocess_quote_for_numeric_scan(quote: str) -> str:
    cleaned = quote.replace("\u03bc", "u").replace("\u00b5", "u")
    cleaned = cleaned.replace("\u2212", "-").replace("\u2013", "-").replace("\u2014", "-")
    cleaned = re.sub(r"(?<=\d),(?=\d{3}\b)", "", cleaned)
    return cleaned


def _extract_number_tokens_from_quote(quote: str) -> List[Tuple[float, str]]:
    """
    Extract `(numeric_value, trailing_text)` tuples from `quote`, parsing
    scientific notation (`a × 10^b`, `10⁻⁴`, `ae-b`) atomically without leaking
    mantissa/base/exponents or unit exponents (`cm-2`, `cm⁻¹`) as standalone numbers.
    """
    cleaned = _preprocess_quote_for_numeric_scan(quote)
    tokens: List[Tuple[float, str]] = []
    for match in _QUOTE_NUMERIC_TOKEN_RE.finditer(cleaned):
        start = match.start()
        raw_token = match.group(0)
        # Skip unit exponents attached to ASCII letters (e.g. cm-2, cm^-1, Ah-1, cm2)
        if start >= 1 and cleaned[start - 1].isascii() and cleaned[start - 1].isalpha():
            continue
        if (
            start >= 2
            and "." not in raw_token
            and cleaned[start - 1] in ("-", "+", "^")
            and cleaned[start - 2].isascii()
            and cleaned[start - 2].isalpha()
        ):
            continue
        if (
            start >= 3
            and "." not in raw_token
            and cleaned[start - 1] in ("-", "+")
            and cleaned[start - 2] == "^"
            and cleaned[start - 3].isascii()
            and cleaned[start - 3].isalpha()
        ):
            continue

        val: Optional[float] = None
        try:
            if match.group("sci_mant") is not None:
                mant = float(match.group("sci_mant"))
                raw_exp = (
                    match.group("sci_exp_caret")
                    or match.group("sci_exp_sup")
                    or match.group("sci_exp_plain")
                )
                exp_ascii = re.sub(r"\s+", "", raw_exp.translate(_SUPERSCRIPT_TO_ASCII))
                val = mant * (10.0 ** int(exp_ascii))
            elif match.group("pow_exp_caret") is not None or match.group("pow_exp_sup") is not None:
                raw_exp = match.group("pow_exp_caret") or match.group("pow_exp_sup")
                exp_ascii = re.sub(r"\s+", "", raw_exp.translate(_SUPERSCRIPT_TO_ASCII))
                val = 10.0 ** int(exp_ascii)
            elif match.group("enot") is not None:
                val = float(match.group("enot"))
            elif match.group("plain") is not None:
                val = float(match.group("plain"))
        except (ValueError, OverflowError):
            continue

        if val is not None and math.isfinite(val):
            tokens.append((val, cleaned[match.end() :]))
    return tokens


def _extract_numbers_from_quote(quote: str) -> List[float]:
    return [val for val, _ in _extract_number_tokens_from_quote(quote)]


def _quote_supports_numeric_value(field_name: str, value: float, quote: str) -> bool:
    """Check that a verified verbatim quote actually contains a number consistent with `value`."""
    q_low = quote.lower()
    target = float(value)
    if field_name == "operating_temp_C" and math.isclose(target, 25.0, abs_tol=1e-4):
        if "room temperature" in q_low or "ambient temperature" in q_low or "rt" in re.findall(r"\b[a-z]+\b", q_low):
            return True

    if field_name == "reported_np_ratio" and math.isclose(target, 0.0, abs_tol=1e-4):
        if any(tok in q_low for tok in ("anode-free", "anode free", "zero-excess", "zero excess")):
            return True

    cleaned_quote = _preprocess_quote_for_numeric_scan(quote)
    tokens = _extract_number_tokens_from_quote(quote)
    field_conversions = _FIELD_UNIT_CONVERSIONS.get(field_name, ())

    for num, trailing in tokens:
        if math.isclose(num, target, rel_tol=1e-3, abs_tol=1e-6):
            return True
        if not field_conversions:
            continue
        trailing_prefix = trailing.lstrip(" -")
        has_immediate_unit = bool(_IMMEDIATE_UNIT_HEAD_RE.match(trailing_prefix))
        for unit_re, factor in field_conversions:
            matched_unit = (
                bool(unit_re.match(trailing_prefix))
                if has_immediate_unit
                else bool(unit_re.search(cleaned_quote))
            )
            if matched_unit and math.isclose(num * factor, target, rel_tol=1e-3, abs_tol=1e-6):
                return True
    return False


def _split_source_by_page(source_text: str) -> List[Tuple[int, str]]:
    """Split text with `[Page N]` markers into `(page_number, page_text)` tuples."""
    matches = list(_PAGE_MARKER_RE.finditer(source_text))
    if not matches:
        return []
    pages: List[Tuple[int, str]] = []
    for idx, match in enumerate(matches):
        page_num = int(match.group(1))
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(source_text)
        pages.append((page_num, source_text[start:end]))
    return pages


def _infer_page_number_for_quote(
    quote: str,
    page_slices: Sequence[Tuple[int, str]],
) -> Optional[int]:
    for page_num, page_text in page_slices:
        if verify_verbatim_quote(quote, page_text):
            return page_num
    return None


def _canonical_tier2_field(field_name: str) -> str:
    key = field_name.strip()
    return _TIER2_FIELD_ALIASES.get(key.lower(), key)


def enforce_zero_fabrication_and_grounding(
    metrics: ExtractedExperimentalMetrics,
    source_text: str,
    *,
    strict_quote_grounding: bool = True,
) -> Tuple[ExtractedExperimentalMetrics, List[str]]:
    """
    Enforce the Zero-Fabrication & Verbatim-Grounding mandate on Tier 2 output:
    1. Keep only `evidence_quotes` whose quote text actually appears in `source_text`.
    2. Automatically infer missing `page_number` values from `[Page N]` markers.
    3. When `strict_quote_grounding=True`, nullify any quantitative parameter that lacks
       a verified verbatim quote containing a numerically consistent value, and record
       the dropped fields in `extraction_notes`.
    """
    page_slices = _split_source_by_page(source_text)

    verified_quotes: List[VerbatimEvidence] = []
    quotes_by_field: Dict[str, List[VerbatimEvidence]] = {}

    for ev in metrics.evidence_quotes:
        if not verify_verbatim_quote(ev.quote, source_text):
            continue
        canonical_field = _canonical_tier2_field(ev.field_name)
        inferred_page = ev.page_number
        if inferred_page is None and page_slices:
            inferred_page = _infer_page_number_for_quote(ev.quote, page_slices)
        verified = VerbatimEvidence(
            field_name=canonical_field,
            quote=ev.quote,
            page_number=inferred_page,
            section=ev.section,
        )
        verified_quotes.append(verified)
        quotes_by_field.setdefault(canonical_field, []).append(verified)

    dropped_fields: List[str] = []
    surviving_quotes: List[VerbatimEvidence] = []

    if strict_quote_grounding:
        # Track which (field_name, quote) pairs remain valid after numeric consistency checks
        valid_field_quotes: Dict[str, List[VerbatimEvidence]] = {}

        for field_name in _TIER2_GROUNDED_NUMERIC_FIELDS:
            val = getattr(metrics, field_name)
            if val is None:
                continue
            candidates = quotes_by_field.get(field_name, [])
            matching = [
                ev for ev in candidates if _quote_supports_numeric_value(field_name, float(val), ev.quote)
            ]
            if matching:
                valid_field_quotes[field_name] = matching
            else:
                setattr(metrics, field_name, None)
                dropped_fields.append(field_name)

        # Verify cell_format grounding when non-UNKNOWN
        if metrics.cell_format != CellFormat.UNKNOWN:
            cf_quotes = quotes_by_field.get("cell_format", [])
            if cf_quotes:
                valid_field_quotes["cell_format"] = cf_quotes
            else:
                # Allow if cell format signal itself is explicitly present in source_text
                inferred_from_text, _ = _detect_cell_format_with_quote(source_text)
                if inferred_from_text != metrics.cell_format:
                    metrics.cell_format = CellFormat.UNKNOWN
                    dropped_fields.append("cell_format")

        # Keep verified quotes for grounded fields + any qualitative fields (cathode, anode, etc.)
        grounded_numeric_set = set(_TIER2_GROUNDED_NUMERIC_FIELDS)
        seen_pairs: set[Tuple[str, str]] = set()
        for ev in verified_quotes:
            if ev.field_name in grounded_numeric_set or ev.field_name == "cell_format":
                if ev not in valid_field_quotes.get(ev.field_name, []):
                    continue
            pair = (ev.field_name, _normalize_for_quote_match(ev.quote))
            if pair not in seen_pairs:
                seen_pairs.add(pair)
                surviving_quotes.append(ev)
    else:
        surviving_quotes = verified_quotes

    metrics.evidence_quotes = surviving_quotes

    if dropped_fields:
        note = f"Dropped ungrounded field(s) under Zero-Fabrication policy: {', '.join(dropped_fields)}."
        if metrics.extraction_notes:
            metrics.extraction_notes = f"{metrics.extraction_notes} {note}".strip()
        else:
            metrics.extraction_notes = note

    return metrics, dropped_fields


def parse_tier2_response(
    raw_response: str,
    *,
    source_text: str,
    document_title: str,
    track: TechTrack = TechTrack.QSE_LMB,
    paper_id: Optional[str] = None,
    source_filename: Optional[str] = None,
    strict_quote_grounding: bool = True,
) -> ExtractedExperimentalMetrics:
    """
    Parse and validate a Tier 2 full-text experimental JSON response and enforce
    Zero-Fabrication verbatim-quote grounding against `source_text`.
    """
    cleaned = clean_llm_json_output(raw_response)
    if not cleaned:
        raise Tier2ParseError("Empty LLM response for Tier 2 extraction.")
    try:
        payload = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise Tier2ParseError(f"Malformed JSON in Tier 2 response: {exc}") from exc

    if not isinstance(payload, dict):
        raise Tier2ParseError(f"Tier 2 response must be a JSON object, got {type(payload).__name__}.")

    data = dict(payload)
    if not data.get("document_title") or not str(data.get("document_title")).strip():
        data["document_title"] = document_title
    if paper_id is not None and not data.get("paper_id"):
        data["paper_id"] = paper_id
    if source_filename is not None and not data.get("source_filename"):
        data["source_filename"] = source_filename
    data["track"] = track

    # Normalize raw evidence_quotes safely (drop malformed entries instead of crashing)
    raw_quotes = data.get("evidence_quotes")
    parsed_quotes: List[Dict[str, Any]] = []
    if isinstance(raw_quotes, list):
        for item in raw_quotes:
            if not isinstance(item, dict):
                continue
            fn = str(item.get("field_name") or "").strip()
            qt = str(item.get("quote") or "").strip()
            if fn and qt:
                pg = coerce_optional_int(item.get("page_number"))
                parsed_quotes.append(
                    {
                        "field_name": fn,
                        "quote": qt,
                        "page_number": pg if (pg is not None and pg >= 1) else None,
                        "section": item.get("section"),
                    }
                )
    data["evidence_quotes"] = parsed_quotes

    # B-08: Sanitize non-positive (<= 0) optional gt=0 float fields to None before validation
    sanitized_fields: List[str] = []
    for field_name in _TIER2_STRICTLY_POSITIVE_FLOAT_FIELDS:
        if field_name not in data or data[field_name] is None:
            continue
        parsed_val = coerce_optional_float(data[field_name])
        if parsed_val is not None and parsed_val <= 0.0:
            logger.warning(
                "Sanitizing non-positive Tier 2 field %s=%r to None before schema validation.",
                field_name,
                data[field_name],
            )
            data[field_name] = None
            sanitized_fields.append(field_name)

    try:
        metrics = ExtractedExperimentalMetrics.model_validate(data)
    except Exception as exc:
        raise Tier2ParseError(f"Tier 2 schema validation failed: {exc}") from exc

    if sanitized_fields:
        sanitized_note = (
            f"Sanitized non-positive optional field(s) to None: {', '.join(sanitized_fields)}."
        )
        if metrics.extraction_notes:
            metrics.extraction_notes = f"{metrics.extraction_notes} {sanitized_note}".strip()
        else:
            metrics.extraction_notes = sanitized_note

    metrics, _ = enforce_zero_fabrication_and_grounding(
        metrics,
        source_text=source_text,
        strict_quote_grounding=strict_quote_grounding,
    )
    return metrics


# =============================================================================
# Deterministic Offline Heuristic Tier 2 Extractor (Zero-Fabrication Compliant)
# =============================================================================


def _segment_verbatim_units(text: str) -> List[str]:
    """
    Split manuscript text into verbatim sentence / table-row snippets, where every
    returned string is guaranteed to be an exact substring of `text`.
    """
    units: List[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or _PAGE_MARKER_RE.match(line):
            continue
        if line.startswith("|") and line.endswith("|"):
            # Skip markdown table separator rows
            if re.match(r"^\|[\s:\-|]+\|$", line):
                continue
            units.append(line)
            continue
        # Split prose line into verbatim sentences
        start = 0
        for sep in re.finditer(r"(?<=[.!?])\s+(?=[A-Z0-9(\[])", line):
            seg = line[start : sep.start()].strip()
            if seg:
                units.append(seg)
            start = sep.end()
        tail = line[start:].strip()
        if tail:
            units.append(tail)
    return units


def _match_first_numeric_in_units(
    units: Sequence[str],
    patterns: Sequence[str],
    *,
    required_keywords: Optional[Sequence[str]] = None,
    exclude_regex: Optional[re.Pattern[str]] = None,
    min_value: Optional[float] = None,
    max_value: Optional[float] = None,
) -> Tuple[Optional[float], Optional[str]]:
    """Search verbatim units with ordered regex patterns, returning `(value, verbatim_unit)`."""
    for pat in patterns:
        compiled = re.compile(pat, re.IGNORECASE)
        for unit in units:
            if exclude_regex is not None and exclude_regex.search(unit):
                continue
            if required_keywords is not None:
                unit_low = unit.lower()
                if not any(kw in unit_low for kw in required_keywords):
                    continue
            match = compiled.search(unit)
            if not match:
                continue
            raw_num = next((g for g in match.groups() if g is not None), None)
            if raw_num is None:
                continue
            cleaned_num = re.sub(r"\s+", "", raw_num).replace("\u2212", "-").replace("\u2013", "-")
            cleaned_num = re.sub(r"(?<=\d),(?=\d{3}\b)", "", cleaned_num)
            try:
                val = float(cleaned_num)
            except ValueError:
                continue
            if min_value is not None and val < min_value:
                continue
            if max_value is not None and val > max_value:
                continue
            return val, unit
    return None, None


def _detect_cell_format_with_quote(text: str) -> Tuple[CellFormat, Optional[str]]:
    """Detect highest-readiness explicitly stated cell format with its verbatim sentence/row."""
    units = _segment_verbatim_units(text)
    format_patterns: Tuple[Tuple[CellFormat, str], ...] = (
        (
            CellFormat.MULTI_LAYER_POUCH,
            r"\b(?:multi[- ]?layer\s+pouch|multilayer\s+pouch|stacked\s+pouch|"
            r"\d+(?:\.\d+)?\s*ah(?:\s+class|\s+level)?\s+pouch)\b",
        ),
        (
            CellFormat.SINGLE_LAYER_POUCH,
            r"\b(?:single[- ]?layer\s+pouch|mono[- ]?layer\s+pouch|pouch\s+cell)\b",
        ),
        (
            CellFormat.CYLINDRICAL_PRISMATIC,
            r"\b(?:cylindrical\s+cell|prismatic\s+cell|18650|21700|4680)\b",
        ),
        (
            CellFormat.COIN_FULL_CELL,
            r"\b(?:cr2032|cr2025|cr2016|coin\s+(?:full\s+)?cells?|full\s+coin\s+cells?|swagelok|mold\s+cell)\b",
        ),
        (
            CellFormat.SYMMETRIC_OR_HALF_CELL,
            r"\b(?:symmetric\s+cells?|li\s*\|\|\s*li|half[- ]?cells?|li\s*\|\|\s*cu)\b",
        ),
    )
    for fmt, pat in format_patterns:
        compiled = re.compile(pat, re.IGNORECASE)
        for unit in units:
            if compiled.search(unit):
                return fmt, unit
    return CellFormat.UNKNOWN, None


def extract_tier2_heuristic(
    manuscript_text: str,
    *,
    document_title: str,
    track: TechTrack = TechTrack.QSE_LMB,
    paper_id: Optional[str] = None,
    source_filename: Optional[str] = None,
    extraction_notes: Optional[str] = None,
) -> ExtractedExperimentalMetrics:
    """
    Deterministic zero-API-key Tier 2 full-text experimental parameter extractor.

    Strictly obeys Zero-Fabrication:
    - Extracts only explicitly reported numbers from prose or Markdown tables.
    - Leaves omitted parameters as `None` (never guesses or back-calculates N/P or E/C).
    - Attaches an exact verbatim manuscript quote + inferred page number to every
      extracted quantitative field and cell format.
    """
    units = _segment_verbatim_units(manuscript_text)
    page_slices = _split_source_by_page(manuscript_text)
    evidence: List[VerbatimEvidence] = []

    def _record_quote(field_name: str, quote: Optional[str]) -> None:
        if not quote:
            return
        page_num = _infer_page_number_for_quote(quote, page_slices) if page_slices else None
        evidence.append(
            VerbatimEvidence(
                field_name=field_name,
                quote=quote,
                page_number=page_num,
            )
        )

    # Qualitative identity fields (from canonical Li-ion taxonomy)
    electrolyte_system = _first_pattern_match(manuscript_text, ELECTROLYTE_TECH_PATTERNS)
    cathode_material = _first_pattern_match(manuscript_text, CATHODE_PATTERNS)
    anode_material = _first_pattern_match(manuscript_text, ANODE_PATTERNS)

    # 1) Areal loading (mAh/cm2)
    areal_loading, q_areal = _match_first_numeric_in_units(
        units,
        (
            r"(?:areal\s+(?:capacity|loading)|cathode\s+(?:areal\s+)?loading)\s*"
            rf"(?:of|was|is|=|:|~|≈|at|\|)?\s*(\d+(?:\.\d+)?)\s*mA\s*h[\s·•⋅]*{_UNIT_PER_CM2}",
            r"\|\s*[^|\n]*areal[^|\n]*\|\s*(\d+(?:\.\d+)?)\s*(?:mA\s*h[^|\n]*)?\|",
            rf"(\d+(?:\.\d+)?)\s*mA\s*h[\s·•⋅]*{_UNIT_PER_CM2}",
        ),
        required_keywords=("areal", "loading", "cathode"),
        min_value=0.0,
    )
    _record_quote("areal_loading_mAh_cm2", q_areal)

    # 2) Cathode active mass loading (mg/cm2)
    mass_loading, q_mass = _match_first_numeric_in_units(
        units,
        (
            r"(?:mass\s+loading|active\s+material\s+loading|cathode\s+loading)\s*"
            rf"(?:of|was|is|=|:|~|≈|at|\|)?\s*(\d+(?:\.\d+)?)\s*mg[\s·•⋅]*{_UNIT_PER_CM2}",
            rf"(\d+(?:\.\d+)?)\s*mg[\s·•⋅]*{_UNIT_PER_CM2}",
        ),
        min_value=0.0,
    )
    _record_quote("cathode_active_mass_loading_mg_cm2", q_mass)

    # 3) Electrode diameter (mm)
    diameter_mm, q_diam = _match_first_numeric_in_units(
        units,
        (
            r"diameter\s*(?:of|was|is|=|:|\|)?\s*(\d+(?:\.\d+)?)\s*mm\b",
            r"(\d+(?:\.\d+)?)\s*[- ]?mm[- ]?(?:(?:electrode|cathode|anode|disk|disc)\s+)?(?:in\s+)?diameter\b",
            r"[ØøΦφ]\s*(\d+(?:\.\d+)?)\s*mm\b",
        ),
        required_keywords=(
            "electrode",
            "cathode",
            "anode",
            "disk",
            "disc",
            "punch",
            "coin",
            "cr2032",
            "cr2025",
            "cr2016",
            "swagelok",
            "mold cell",
            "mould cell",
            "cell die",
        ),
        exclude_regex=_NON_ELECTRODE_DIAMETER_RE,
        min_value=0.1,
    )
    _record_quote("electrode_diameter_mm", q_diam)

    # 4) Anode-free & Reported N/P ratio (never back-calculated)
    anode_free = False
    anode_free_re = re.compile(r"\b(?:anode[- ]?free|zero[- ]?excess\s+li|li[- ]?free\s+anode)\b", re.IGNORECASE)
    for unit in units:
        if anode_free_re.search(unit):
            anode_free = True
            _record_quote("anode_free", unit)
            break

    reported_np, q_np = _match_first_numeric_in_units(
        units,
        (
            r"\bN\s*/\s*P\s*(?:ratio)?\s*(?:of|was|is|=|:|~|≈|\|)?\s*(\d+(?:\.\d+)?)\b",
        ),
        min_value=0.0,
    )
    _record_quote("reported_np_ratio", q_np)

    # 5) Li foil thickness (µm)
    _li_table_non_thickness = (
        r"(?![^|\n]*(?:molarity|concentration|salt|weight|mass|loading|capacity|"
        r"potential|voltage|current|efficiency|mA\s*h|mg\b|mol\b|mm\b|wt\.?\s*%|vol\.?\s*%|mS\b))"
    )
    li_thickness, q_li = _match_first_numeric_in_units(
        units,
        (
            r"(\d+(?:\.\d+)?)\s*[- ]?(?:µm|μm|um)(?:[- ]?thick)?\s*(?:thin\s+)?(?:Li|lithium)(?:\s+metal)?\s*(?:foil|anode|chip|disk|sheet)\b",
            r"(?:Li|lithium)(?:\s+metal)?\s*(?:foil|anode)\s*(?:thickness\s*(?:of|was|is|=|:|\|)?\s*|\(\s*)(\d+(?:\.\d+)?)\s*(?:µm|μm|um)\b",
            rf"\|{_li_table_non_thickness}\s*[^|\n]*\b(?:Li|lithium)\b[^|\n]*(?:foil|thickness|µm|μm|um)[^|\n]*\|\s*(\d+(?:\.\d+)?)\s*(?:µm|μm|um)?\s*\|",
            rf"\|{_li_table_non_thickness}\s*[^|\n]*\b(?:Li|lithium)\b[^|\n]*(?:anode|metal)[^|\n]*\|\s*(\d+(?:\.\d+)?)\s*(?:µm|μm|um)\s*\|",
            rf"\|{_li_table_non_thickness}\s*[^|\n]*(?:thickness|foil)[^|\n]*\b(?:Li|lithium)\b[^|\n]*\|\s*(\d+(?:\.\d+)?)\s*(?:µm|μm|um)?\s*\|",
        ),
        min_value=0.0,
    )
    _record_quote("li_foil_thickness_um", q_li)

    # 6) Reported E/C ratio (g/Ah and µL/mAh — never back-calculated)
    ec_g_ah, q_ec_g = _match_first_numeric_in_units(
        units,
        (
            rf"E\s*/\s*C\s*(?:ratio)?\s*(?:of|was|is|=|:|~|≈|\|)?\s*(\d+(?:\.\d+)?)\s*g[\s·•⋅]*{_UNIT_PER_AH}",
            rf"\|\s*[^|\n]*E\s*/\s*C[^|\n]*\|\s*(\d+(?:\.\d+)?)\s*g[\s·•⋅]*{_UNIT_PER_AH}[^|\n]*\|",
            rf"(\d+(?:\.\d+)?)\s*g[\s·•⋅]*{_UNIT_PER_AH}",
        ),
        min_value=0.0,
    )
    _record_quote("reported_ec_ratio_g_Ah", q_ec_g)

    ec_ul_mah, q_ec_ul = _match_first_numeric_in_units(
        units,
        (
            rf"E\s*/\s*C\s*(?:ratio)?\s*(?:of|was|is|=|:|~|≈|\|)?\s*(\d+(?:\.\d+)?)\s*(?:µL|μL|uL)[\s·•⋅]*{_UNIT_PER_MAH}",
            rf"(\d+(?:\.\d+)?)\s*(?:µL|μL|uL)[\s·•⋅]*{_UNIT_PER_MAH}",
        ),
        min_value=0.0,
    )
    _record_quote("reported_ec_ratio_uL_mAh", q_ec_ul)

    # 7) Electrolyte volume (µL) & density (g/mL)
    elec_vol, q_vol = _match_first_numeric_in_units(
        units,
        (
            r"(\d+(?:\.\d+)?)\s*(?:µL|μL|uL)\s*(?:of\s+)?(?:(?:precursor|liquid|carbonate|ether|fluorinated|gel)\s+)?electrolyte\b",
            r"electrolyte\s+(?:volume|amount|dosage)\s*(?:of|was|is|=|:|\|)?\s*(\d+(?:\.\d+)?)\s*(?:µL|μL|uL)\b",
        ),
        min_value=0.0,
    )
    _record_quote("electrolyte_volume_uL", q_vol)

    _density_unit = rf"g[\s·•⋅]*(?:{_UNIT_PER_ML}|{_UNIT_PER_CM3})"
    elec_density, q_dens = _match_first_numeric_in_units(
        units,
        (
            rf"(?:electrolyte|precursor|solvent|QSE|GPE)(?:\s+[a-z0-9\-]+){{0,3}}\s*(?:\(\s*)?density\s*"
            rf"(?:of|was|is|=|:|\|)?\s*(\d+(?:\.\d+)?)\s*{_density_unit}",
            rf"\|\s*[^|\n]*(?:electrolyte|precursor|solvent|QSE|GPE)[^|\n]*density[^|\n]*\|\s*(\d+(?:\.\d+)?)\s*{_density_unit}[^|\n]*\|",
            rf"\|\s*[^|\n]*(?:electrolyte|precursor|solvent|QSE|GPE)[^|\n]*density[^|\n]*{_density_unit}[^|\n]*\|\s*(\d+(?:\.\d+)?)\s*\|",
        ),
        exclude_regex=_NON_ELECTROLYTE_DENSITY_EXPLICIT_RE,
        min_value=0.1,
        max_value=5.0,
    )
    if elec_density is None:
        elec_density, q_dens = _match_first_numeric_in_units(
            units,
            (
                rf"density\s*(?:of|was|is|=|:|\|)?\s*(\d+(?:\.\d+)?)\s*{_density_unit}",
            ),
            required_keywords=("electrolyte", "solvent", "precursor", "qse", "gpe"),
            exclude_regex=_NON_ELECTROLYTE_DENSITY_STRICT_RE,
            min_value=0.1,
            max_value=5.0,
        )
    _record_quote("electrolyte_density_g_mL", q_dens)

    # 8) QSE liquid plasticizer fraction (wt%)
    plasticizer, q_plast = _match_first_numeric_in_units(
        units,
        (
            r"(\d+(?:\.\d+)?)\s*wt\.?\s*%\s*(?:of\s+)?(?:liquid\s+)?(?:plasticizer|liquid\s+electrolyte|solvent)\b",
            r"(?:liquid\s+(?:plasticizer|electrolyte|content|fraction)|plasticizer\s+(?:content|fraction))\s*(?:of|was|is|=|:|\|)?\s*(\d+(?:\.\d+)?)\s*wt\.?\s*%",
        ),
        min_value=0.0,
        max_value=100.0,
    )
    _record_quote("liquid_plasticizer_wt_pct", q_plast)

    # 9) SSB stack pressure (MPa)
    stack_pressure, q_press = _match_first_numeric_in_units(
        units,
        (
            r"(?:stack|external|applied|uniaxial|operating)\s+pressure\s*(?:of|was|is|=|:|at|\|)?\s*(\d+(?:\.\d+)?)\s*MPa\b",
            r"under\s+(?:a\s+)?(?:pressure\s+of\s+)?(\d+(?:\.\d+)?)\s*MPa\b",
            r"\|\s*[^|\n]*pressure[^|\n]*\|\s*(\d+(?:\.\d+)?)\s*MPa[^|\n]*\|",
        ),
        exclude_regex=_FABRICATION_PRESSURE_CONTEXT_RE,
        min_value=0.0,
    )
    _record_quote("stack_pressure_MPa", q_press)

    # 10) Electrolyte / separator thickness (µm)
    sep_thickness, q_sep = _match_first_numeric_in_units(
        units,
        (
            r"(\d+(?:\.\d+)?)\s*[- ]?(?:µm|μm|um)(?:[- ]?thick)?\s*(?:[A-Za-z0-9\-/]+\s+){0,2}"
            r"(?:QSE|GPE|SSE|SPE|separator|membrane|solid\s+electrolyte|electrolyte\s+(?:layer|membrane|film|pellet))\b",
            r"(?:separator|membrane|(?:solid|gel|polymer|QSE|SSE)\s+electrolyte(?:\s+(?:layer|membrane|film|pellet))?)\s*"
            r"(?:thickness\s*(?:of|was|is|=|:|\|)?\s*|\(\s*)(\d+(?:\.\d+)?)\s*(?:µm|μm|um)\b",
        ),
        min_value=0.0,
    )
    _record_quote("electrolyte_separator_thickness_um", q_sep)

    # 11) Sub-zero cold test temperature & operating temperature (°C)
    cold_temp, q_cold = _match_first_numeric_in_units(
        units,
        (
            r"\|\s*[^|\n]*cold[^|\n]*\|\s*([−\-–]\s*\d+(?:\.\d+)?)\s*(?:°?\s*C|℃)\s*\|",
            rf"(?:down\s+to|at|to|operating\s+at|cycled\s+at|tested\s+at)\s*([−\-–]\s*\d+(?:\.\d+)?)\s*{_UNIT_OPT_DEG_C}",
        ),
        min_value=-100.0,
        max_value=0.0,
    )
    _record_quote("cold_test_temp_C", q_cold)

    op_temp, q_op = _match_first_numeric_in_units(
        units,
        (
            r"\|\s*[^|\n]*operating\s+temp[^|\n]*\|\s*(\d+(?:\.\d+)?)\s*(?:°\s*C|℃|C)\s*\|",
            r"(?:operating\s+temperature|room\s+temperature|cycled\s+at|tested\s+at|measured\s+at|conductivity[^.;]*at)\s*"
            rf"(?:of|was|is|=|:|\()?\s*(\d+(?:\.\d+)?)\s*{_UNIT_DEG_C}",
            rf"(?:at)\s+(\d+(?:\.\d+)?)\s*{_UNIT_DEG_C}",
        ),
        exclude_regex=_SYNTHESIS_TEMP_CONTEXT_RE,
        min_value=0.0,
        max_value=150.0,
    )
    if op_temp is None:
        # ASCII fallback (e.g., '25 C' without degree symbol); require >= 15 C so C-rates like '0.1 C' or '1 C' never match
        op_temp, q_op = _match_first_numeric_in_units(
            units,
            (
                r"(?:operating\s+temperature|room\s+temperature|cycled\s+at|tested\s+at|measured\s+at|conductivity[^.;]*at)\s*"
                r"(?:of|was|is|=|:|\()?\s*(\d+(?:\.\d+)?)\s+C\b",
                r"(?:at)\s+(\d+(?:\.\d+)?)\s+C\b",
            ),
            exclude_regex=_SYNTHESIS_TEMP_CONTEXT_RE,
            min_value=15.0,
            max_value=150.0,
        )
    _record_quote("operating_temp_C", q_op)

    # 12) Cell format & cell capacity (mAh)
    cell_format, q_fmt = _detect_cell_format_with_quote(manuscript_text)
    if cell_format != CellFormat.UNKNOWN:
        _record_quote("cell_format", q_fmt)

    cap_ah, q_cap_ah = _match_first_numeric_in_units(
        units,
        (
            r"(\d+(?:\.\d+)?)\s*A\s*h\s+(?:multi[- ]?layer\s+|single[- ]?layer\s+)?(?:pouch|full|prismatic|cylindrical)\b",
            r"(?:pouch|full)\s+cell\s*\(\s*(\d+(?:\.\d+)?)\s*A\s*h\s*\)",
        ),
        min_value=0.01,
    )
    cell_cap_mah: Optional[float] = None
    if cap_ah is not None:
        cell_cap_mah = round(cap_ah * 1000.0, 4)
        _record_quote("cell_capacity_mAh", q_cap_ah)
    else:
        cap_mah, q_cap_mah = _match_first_numeric_in_units(
            units,
            (
                r"(\d+(?:\.\d+)?)\s*mA\s*h\s+(?:multi[- ]?layer\s+|single[- ]?layer\s+)?(?:pouch|full|coin)\b",
                r"(?:pouch|full|coin)\s+cell\s*\(\s*(\d+(?:\.\d+)?)\s*mA\s*h\s*\)",
            ),
            min_value=0.1,
        )
        if cap_mah is not None:
            cell_cap_mah = cap_mah
            _record_quote("cell_capacity_mAh", q_cap_mah)

    # 13) Performance context: cycle life, retention, CE, ionic conductivity
    cycles_val, q_cyc = _match_first_numeric_in_units(
        units,
        (
            r"\|\s*[^|\n]*cycle\s*life[^|\n]*\|\s*(\d{2,5})\s*cycles?[^|\n]*\|",
            r"(?:after|over|for)\s+(\d{2,5})\s+cycles\b",
        ),
        min_value=1.0,
    )
    cycle_life = int(round(cycles_val)) if cycles_val is not None else None
    _record_quote("cycle_life_count", q_cyc)

    retention, q_ret = _match_first_numeric_in_units(
        units,
        (
            r"\|\s*[^|\n]*retention[^|\n]*\|\s*(\d+(?:\.\d+)?)\s*%[^|\n]*\|",
            r"(?:retained|retention\s*(?:of|was|is|=|:)?|achieved)\s*(\d+(?:\.\d+)?)\s*%\s*(?:capacity(?:\s+retention)?)?",
        ),
        required_keywords=("retent", "retained"),
        min_value=0.0,
        max_value=120.0,
    )
    _record_quote("capacity_retention_pct", q_ret)

    ce_pct, q_ce = _match_first_numeric_in_units(
        units,
        (
            r"\|\s*[^|\n]*coulombic\s+efficiency[^|\n]*\|\s*(\d+(?:\.\d+)?)\s*%[^|\n]*\|",
            r"(?:coulombic\s+efficiency|CE)\s*(?:of|was|is|=|:)?\s*(\d+(?:\.\d+)?)\s*%",
        ),
        min_value=0.0,
        max_value=105.0,
    )
    _record_quote("coulombic_efficiency_pct", q_ce)

    ionic_cond, q_cond = _match_first_numeric_in_units(
        units,
        (
            rf"(\d+(?:\.\d+)?)\s*mS[\s·•⋅]*{_UNIT_PER_CM1}",
        ),
        min_value=0.0,
    )
    _record_quote("ionic_conductivity_mS_cm", q_cond)

    return ExtractedExperimentalMetrics(
        paper_id=paper_id,
        document_title=document_title,
        source_filename=source_filename,
        track=track,
        electrolyte_system=electrolyte_system,
        cathode_material=cathode_material,
        anode_material=anode_material,
        areal_loading_mAh_cm2=areal_loading,
        cathode_active_mass_loading_mg_cm2=mass_loading,
        electrode_diameter_mm=diameter_mm,
        reported_np_ratio=reported_np,
        li_foil_thickness_um=li_thickness,
        anode_free=anode_free,
        reported_ec_ratio_g_Ah=ec_g_ah,
        reported_ec_ratio_uL_mAh=ec_ul_mah,
        electrolyte_volume_uL=elec_vol,
        electrolyte_density_g_mL=elec_density,
        liquid_plasticizer_wt_pct=plasticizer,
        stack_pressure_MPa=stack_pressure,
        electrolyte_separator_thickness_um=sep_thickness,
        operating_temp_C=op_temp,
        cold_test_temp_C=cold_temp,
        cell_format=cell_format,
        cell_capacity_mAh=cell_cap_mah,
        cycle_life_count=cycle_life,
        capacity_retention_pct=retention,
        coulombic_efficiency_pct=ce_pct,
        ionic_conductivity_mS_cm=ionic_cond,
        evidence_quotes=evidence,
        extraction_notes=extraction_notes,
    )


# =============================================================================
# Tier 2 Full-Text Extractor Class (LLM + Grounding + Offline Fallback)
# =============================================================================


@dataclass
class Tier2ExtractionResult:
    """Combined output of `Tier2FullTextExtractor.extract_from_pdf`."""

    metrics: ExtractedExperimentalMetrics
    document: ParsedPDFDocument
    extraction_method: str = "heuristic"
    llm_requests_used: int = 0
    warnings: List[str] = field(default_factory=list)
    model_name: str = ""
    fallback_reason: Optional[str] = None


class Tier2FullTextExtractor:
    """
    Tier 2 full-text experimental parameter extractor for Tab 2 Practical Reality Audit.

    - Uses `scouting/pdf_reader.py` (`pdfplumber` primary + `pypdf` fallback) for
      table-aware, two-column, cleaned manuscript text.
    - Calls Gemini (`interactions.create` with `TIER2_RESPONSE_SCHEMA`, or
      `models.generate_content` fallback) with proactive RPM pacing and transient
      429/503 retries; raises `HardQuotaError` on hard daily RPD exhaustion.
    - Enforces strict Zero-Fabrication verbatim-quote grounding on LLM outputs.
    - Automatically falls back to deterministic `extract_tier2_heuristic` in
      zero-API-key mode or if LLM output fails JSON parsing.
    """

    def __init__(
        self,
        *,
        api_key: Optional[str] = None,
        model_name: str = DEFAULT_TIER2_MODEL,
        min_request_interval_sec: float = DEFAULT_MIN_REQUEST_INTERVAL_SEC,
        max_transient_retries: int = DEFAULT_TRANSIENT_MAX_RETRIES,
        transient_backoff_base_sec: float = DEFAULT_TRANSIENT_BACKOFF_BASE_SEC,
        max_context_chars: int = 45000,
        genai_client: Optional[Any] = None,
        llm_caller: Optional[Callable[[str], str]] = None,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.model_name = model_name
        self.max_transient_retries = max(0, int(max_transient_retries))
        self.transient_backoff_base_sec = max(0.0, float(transient_backoff_base_sec))
        self.max_context_chars = max(2000, int(max_context_chars))
        self._clock = clock
        self._sleeper = sleeper
        self._pacer = RequestPacer(
            min_interval_sec=min_request_interval_sec,
            clock=clock,
            sleeper=sleeper,
        )
        self._llm_caller = llm_caller
        self._genai_client = genai_client
        self.api_key = api_key
        self._client_init_error: Optional[BaseException] = None

        if self._llm_caller is None and self._genai_client is None and self.api_key:
            google_genai, _ = _import_google_genai()
            if google_genai is not None:
                try:
                    self._genai_client = google_genai.Client(api_key=self.api_key)
                except Exception as exc:
                    logger.warning(
                        "Failed to initialize google-genai Client for Tier 2: %s",
                        redact_api_keys(str(exc), extra_secrets=(self.api_key,)),
                    )
                    self._genai_client = None
                    self._client_init_error = exc

        self.last_extraction_method: str = "heuristic"
        self.last_llm_requests_used: int = 0
        self.last_fallback_reason: Optional[str] = None

    @property
    def has_llm(self) -> bool:
        return (
            self._llm_caller is not None
            or self._genai_client is not None
            or self._client_init_error is not None
        )

    def _invoke_gemini_once(self, prompt: str) -> str:
        if self._llm_caller is not None:
            return self._llm_caller(prompt)

        if self._client_init_error is not None:
            raise self._client_init_error

        client = self._genai_client
        if client is None:
            raise RuntimeError("No Gemini client configured for Tier 2 extraction.")

        if hasattr(client, "interactions") and hasattr(client.interactions, "create"):
            try:
                interaction = client.interactions.create(
                    model=self.model_name,
                    input=prompt,
                    system_instruction=TIER2_SYSTEM_INSTRUCTION,
                    response_mime_type="application/json",
                    response_format=TIER2_RESPONSE_SCHEMA,
                    generation_config={"temperature": 0.0},
                    store=False,
                )
                output_text = getattr(interaction, "output_text", None)
                if isinstance(output_text, str) and output_text.strip():
                    return output_text
                steps = getattr(interaction, "steps", None) or []
                collected: List[str] = []
                for step in steps:
                    if getattr(step, "type", None) == "model_output":
                        for part in getattr(step, "content", None) or []:
                            txt = getattr(part, "text", None)
                            if isinstance(txt, str):
                                collected.append(txt)
                if collected:
                    return "\n".join(collected)
                # Empty response from Interactions call: inspect status & errors so auth/quota/server
                # failures stop or classify accurately without triggering an unpaced second request.
                reason, is_api_err = _inspect_empty_interaction(
                    interaction,
                    extra_secrets=(self.api_key,),
                )
                if is_api_err:
                    raise RuntimeError(reason)
                return ""
            except Exception as inter_err:
                if (
                    is_fatal_api_error(inter_err)
                    or is_hard_quota_error(inter_err)
                    or is_transient_rate_error(inter_err)
                ):
                    raise
                if not (hasattr(client, "models") and hasattr(client.models, "generate_content")):
                    raise
                logger.warning(
                    "Tier 2 Interactions API failed for model %s (%s); retrying via models.generate_content.",
                    self.model_name,
                    redact_api_keys(str(inter_err), extra_secrets=(self.api_key,)),
                )

        if hasattr(client, "models") and hasattr(client.models, "generate_content"):
            _, google_genai_types = _import_google_genai()
            response_schema = _to_genai_response_schema(TIER2_RESPONSE_SCHEMA)
            config: Any
            if google_genai_types is not None and hasattr(google_genai_types, "GenerateContentConfig"):
                config = google_genai_types.GenerateContentConfig(
                    system_instruction=TIER2_SYSTEM_INSTRUCTION,
                    response_mime_type="application/json",
                    response_schema=response_schema,
                    temperature=0.0,
                )
            else:
                config = {
                    "system_instruction": TIER2_SYSTEM_INSTRUCTION,
                    "response_mime_type": "application/json",
                    "response_schema": response_schema,
                    "temperature": 0.0,
                }
            response = client.models.generate_content(
                model=self.model_name,
                contents=prompt,
                config=config,
            )
            return getattr(response, "text", "") or ""

        raise RuntimeError(
            "Configured genai_client exposes neither interactions.create nor models.generate_content."
        )

    def _call_with_pacing_and_retries(self, prompt: str) -> Tuple[str, int]:
        calls_made = 0
        for attempt in range(self.max_transient_retries + 1):
            self._pacer.wait()
            calls_made += 1
            try:
                raw_text = self._invoke_gemini_once(prompt)
                return raw_text, calls_made
            except Exception as exc:
                if is_fatal_api_error(exc):
                    fatal_err = FatalAPIError(
                        _format_fatal_api_error(
                            exc,
                            model_name=self.model_name,
                            extra_secrets=(self.api_key,),
                        )
                    )
                    fatal_err.calls_made = calls_made  # type: ignore[attr-defined]
                    raise fatal_err from exc

                if is_hard_quota_error(exc):
                    quota_err = HardQuotaError(
                        redact_api_keys(str(exc), extra_secrets=(self.api_key,))
                    )
                    quota_err.calls_made = calls_made  # type: ignore[attr-defined]
                    raise quota_err from exc

                if is_transient_rate_error(exc):
                    if attempt < self.max_transient_retries:
                        backoff = self.transient_backoff_base_sec * (2 ** attempt)
                        logger.warning(
                            "Transient Tier 2 Gemini error on attempt %d/%d (%s). Backing off %.1fs...",
                            attempt + 1,
                            self.max_transient_retries + 1,
                            redact_api_keys(str(exc), extra_secrets=(self.api_key,)),
                            backoff,
                        )
                        if backoff > 0.0:
                            self._sleeper(backoff)
                        continue
                    if _is_rate_or_quota_429(exc):
                        quota_err = HardQuotaError(
                            redact_api_keys(
                                f"Persistent 429 / quota exhaustion after {attempt + 1} attempts: {exc}",
                                extra_secrets=(self.api_key,),
                            )
                        )
                        quota_err.calls_made = calls_made  # type: ignore[attr-defined]
                        raise quota_err from exc
                attached = _attach_calls_made(exc, calls_made)
                if attached is not exc:
                    raise attached from exc
                raise

        raise RuntimeError("Unexpected Tier 2 retry loop termination.")  # pragma: no cover

    def extract_from_text(
        self,
        manuscript_text: str,
        *,
        document_title: str,
        track: TechTrack = TechTrack.QSE_LMB,
        paper_id: Optional[str] = None,
        source_filename: Optional[str] = None,
        strict_quote_grounding: bool = True,
    ) -> ExtractedExperimentalMetrics:
        """
        Extract verbatim-grounded Tier 2 experimental metrics from cleaned manuscript text.
        Uses Gemini when configured, enforcing strict Zero-Fabrication verification, and
        gracefully falls back to `extract_tier2_heuristic` offline or on parse failure.
        """
        self.last_llm_requests_used = 0
        self.last_fallback_reason = None
        resolved_track = TechTrack.coerce(track)
        context_text = select_tier2_context(manuscript_text, max_chars=self.max_context_chars)

        if not self.has_llm:
            self.last_extraction_method = "heuristic"
            return extract_tier2_heuristic(
                manuscript_text,
                document_title=document_title,
                track=resolved_track,
                paper_id=paper_id,
                source_filename=source_filename,
            )

        prompt = build_tier2_extraction_prompt(
            track=resolved_track,
            manuscript_text=context_text,
        )
        try:
            raw_text, calls = self._call_with_pacing_and_retries(prompt)
            self.last_llm_requests_used = calls
            metrics = parse_tier2_response(
                raw_text,
                source_text=manuscript_text,
                document_title=document_title,
                track=resolved_track,
                paper_id=paper_id,
                source_filename=source_filename,
                strict_quote_grounding=strict_quote_grounding,
            )
            self.last_extraction_method = "gemini"
            return metrics
        except (HardQuotaError, FatalAPIError) as stop_err:
            self.last_llm_requests_used = getattr(stop_err, "calls_made", self.last_llm_requests_used)
            raise
        except Exception as err:
            self.last_llm_requests_used = getattr(err, "calls_made", self.last_llm_requests_used)
            safe_err = redact_api_keys(str(err).strip(), extra_secrets=(self.api_key,)) or type(err).__name__
            logger.warning(
                "Tier 2 LLM extraction failed (%s); falling back to deterministic heuristic extractor.",
                safe_err,
            )
            self.last_extraction_method = "heuristic_fallback"
            self.last_fallback_reason = safe_err
            return extract_tier2_heuristic(
                manuscript_text,
                document_title=document_title,
                track=resolved_track,
                paper_id=paper_id,
                source_filename=source_filename,
                extraction_notes=f"Used deterministic rule-based fallback after Gemini error: {safe_err}",
            )

    def extract_from_pdf(
        self,
        pdf_source: Any,
        *,
        track: TechTrack = TechTrack.QSE_LMB,
        document_title: Optional[str] = None,
        paper_id: Optional[str] = None,
        source_filename: Optional[str] = None,
        max_pages: Optional[int] = None,
        strip_references: bool = True,
        strict_quote_grounding: bool = True,
    ) -> Tier2ExtractionResult:
        """
        End-to-end Tab 2 pipeline: parse PDF (`pdfplumber` primary + `pypdf` fallback,
        cleaning, de-hyphenation, reference stripping) -> Tier 2 verbatim-grounded extraction.
        """
        doc = read_pdf(
            pdf_source,
            max_pages=max_pages,
            strip_references=strip_references,
            include_page_markers=True,
            source_filename=source_filename,
        )
        inferred_title = (
            (document_title or "").strip()
            or (doc.metadata.get("title") or "").strip()
            or (Path(doc.source_filename).stem if doc.source_filename else "")
            or "Untitled Manuscript"
        )
        metrics = self.extract_from_text(
            doc.text,
            document_title=inferred_title,
            track=track,
            paper_id=paper_id,
            source_filename=doc.source_filename or source_filename,
            strict_quote_grounding=strict_quote_grounding,
        )
        return Tier2ExtractionResult(
            metrics=metrics,
            document=doc,
            extraction_method=self.last_extraction_method,
            llm_requests_used=self.last_llm_requests_used,
            warnings=list(doc.warnings),
            model_name=self.model_name if self.has_llm else "",
            fallback_reason=self.last_fallback_reason,
        )
