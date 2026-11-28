# -*- coding: utf-8 -*-
"""
JSON Extraction, Validation & Job Attribution Utilities for Planning Stages.

Safely extracts and validates structured JSON objects from LLM responses,
distinguishing truncated output, malformed JSON syntax, and schema validation
failures without corrupting unclosed outer structures.
"""
import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

_logger = logging.getLogger(__name__)


def _strip_code_fences(text: str) -> str:
    """Strip markdown ```json ... ``` or ``` ... ``` fences safely, even if truncated."""
    stripped = (text or '').strip()
    if not stripped:
        return ''
    # Match complete fenced block first
    fence_match = re.search(r'```(?:json|JSON)?\s*\n(.*?)```', stripped, flags=re.DOTALL)
    if fence_match:
        return fence_match.group(1).strip()
    # Handle truncated/unclosed opening fence
    if stripped.startswith('```'):
        first_nl = stripped.find('\n')
        if first_nl != -1:
            stripped = stripped[first_nl + 1:]
        else:
            stripped = re.sub(r'^```(?:json|JSON)?\s*', '', stripped)
        if stripped.endswith('```'):
            stripped = stripped[:-3]
    return stripped.strip()


def _is_likely_truncated(candidate: str, finish_reason: Optional[str] = None) -> bool:
    """Detect whether a JSON string starting with '{' was truncated before closing."""
    if finish_reason and str(finish_reason).lower() in ('length', 'max_tokens'):
        return True
    if not candidate:
        return False

    in_string = False
    escape = False
    brace_depth = 0
    bracket_depth = 0

    for ch in candidate:
        if escape:
            escape = False
            continue
        if ch == '\\' and in_string:
            escape = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if ch == '{':
            brace_depth += 1
        elif ch == '}':
            brace_depth -= 1
        elif ch == '[':
            bracket_depth += 1
        elif ch == ']':
            bracket_depth -= 1

    return in_string or brace_depth > 0 or bracket_depth > 0


is_likely_truncated = _is_likely_truncated


def extract_and_parse_json_object(
    raw_text: str,
    required_keys: Optional[List[str]] = None,
    non_empty_list_keys: Optional[List[str]] = None,
    finish_reason: Optional[str] = None,
) -> Tuple[Optional[Dict[str, Any]], Optional[str], Optional[str]]:
    """
    Extract and parse a top-level JSON object from an LLM response.

    Returns:
        (parsed_dict, error_message, failure_category)
        where failure_category is one of:
        - None (on success)
        - 'truncated_json'
        - 'malformed_json'
        - 'schema_validation_error'
    """
    cleaned = _strip_code_fences(raw_text)
    if not cleaned:
        return None, "Empty response returned by AI model", "malformed_json"

    first_brace = cleaned.find('{')
    if first_brace == -1:
        return (
            None,
            f"Malformed JSON response: no JSON object start '{{' found (length={len(cleaned)} chars)",
            "malformed_json",
        )

    candidate = cleaned[first_brace:]
    decoder = json.JSONDecoder()

    try:
        parsed, _ = decoder.raw_decode(candidate, 0)
    except json.JSONDecodeError as exc:
        if _is_likely_truncated(candidate, finish_reason=finish_reason):
            reason_tag = f"finish_reason={finish_reason}" if finish_reason else "unclosed braces/brackets at EOF"
            return (
                None,
                f"Truncated JSON response ({reason_tag}, chars={len(candidate)}): {exc}",
                "truncated_json",
            )
        return (
            None,
            f"Malformed JSON syntax ({exc})",
            "malformed_json",
        )

    if not isinstance(parsed, dict):
        return (
            None,
            f"Schema validation failed: expected top-level JSON object, got {type(parsed).__name__}",
            "schema_validation_error",
        )

    if required_keys:
        missing = [k for k in required_keys if k not in parsed]
        if missing:
            return (
                None,
                f"Schema validation failed: missing required keys {missing}",
                "schema_validation_error",
            )

    if non_empty_list_keys:
        for k in non_empty_list_keys:
            val = parsed.get(k)
            if not isinstance(val, list) or len(val) == 0:
                return (
                    None,
                    f"Schema validation failed: '{k}' must be a non-empty list",
                    "schema_validation_error",
                )

    return parsed, None, None


def update_job_execution_metadata(
    job: Any,
    stage_code: str,
    response: Dict[str, Any],
    failure_category: Optional[str] = None,
    stage_retries: int = 0,
    execution_role: str = 'executor',
) -> None:
    """
    Update nexora.generation_job.metadata_json with truthful provider/model attribution,
    token usage, cost, retry count, and failure classification.
    """
    if not job:
        return
    try:
        meta = {}
        if getattr(job, 'metadata_json', None):
            try:
                meta = json.loads(job.metadata_json)
            except Exception:
                meta = {}
        if not isinstance(meta, dict):
            meta = {}

        # Preserve original requested provider/model captured at job creation or in response
        if 'requested_provider' not in meta:
            meta['requested_provider'] = response.get('requested_provider') or meta.get('ai_provider')
        if 'requested_model' not in meta:
            meta['requested_model'] = response.get('requested_model') or meta.get('ai_model')

        exec_provider = response.get('provider') or meta.get('executed_provider') or meta.get('ai_provider') or 'unknown'
        exec_model = response.get('model') or meta.get('executed_model') or meta.get('ai_model') or 'unknown'
        reported_model = response.get('reported_model') or None
        is_confirmed = bool(reported_model and reported_model == exec_model)

        if response.get('provider'):
            meta['executed_provider'] = exec_provider
            meta['ai_provider'] = exec_provider
        if response.get('model'):
            meta['executed_model'] = exec_model
            meta['ai_model'] = exec_model
        if reported_model:
            meta['reported_model'] = reported_model
        meta['is_confirmed'] = is_confirmed

        meta['execution_role'] = execution_role
        if 'fallback_occurred' in response:
            meta['fallback_occurred'] = bool(response.get('fallback_occurred'))
        elif meta.get('requested_provider') and meta.get('executed_provider'):
            meta['fallback_occurred'] = (
                meta['requested_provider'] != meta['executed_provider']
                or (
                    meta.get('requested_model') not in (None, '', 'unknown')
                    and meta.get('executed_model') not in (None, '', 'unknown')
                    and meta['requested_model'] != meta['executed_model']
                )
            )

        # Accumulate token & cost metrics across stages on the job
        stage_metrics = meta.get('stage_metrics') if isinstance(meta.get('stage_metrics'), dict) else {}
        p_tok = int(response.get('prompt_tokens') or 0)
        c_tok = int(response.get('completion_tokens') or 0)
        t_tok = int(response.get('total_tokens') or response.get('token_usage') or (p_tok + c_tok) or 0)
        cost_val = float(response.get('cost') or 0.0)
        http_retries = int(response.get('retry_count') or 0)

        stage_metrics[stage_code] = {
            'provider': exec_provider,
            'model': exec_model,
            'reported_model': reported_model,
            'is_confirmed': is_confirmed,
            'role': execution_role,
            'prompt_tokens': p_tok,
            'completion_tokens': c_tok,
            'total_tokens': t_tok,
            'cost_usd': round(cost_val, 6),
            'http_retries': http_retries,
            'json_retries': int(stage_retries or 0),
            'failure_category': failure_category,
        }
        meta['stage_metrics'] = stage_metrics

        meta['prompt_tokens'] = sum(int(v.get('prompt_tokens') or 0) for v in stage_metrics.values())
        meta['completion_tokens'] = sum(int(v.get('completion_tokens') or 0) for v in stage_metrics.values())
        meta['total_tokens'] = sum(int(v.get('total_tokens') or 0) for v in stage_metrics.values())
        meta['cost_usd'] = round(sum(float(v.get('cost_usd') or 0.0) for v in stage_metrics.values()), 6)
        meta['retry_count'] = sum(
            int(v.get('http_retries') or 0) + int(v.get('json_retries') or 0)
            for v in stage_metrics.values()
        )
        if failure_category:
            meta['failure_category'] = failure_category
        elif 'failure_category' in meta and not any(v.get('failure_category') for v in stage_metrics.values()):
            meta.pop('failure_category', None)

        job.metadata_json = json.dumps(meta, indent=4)
    except Exception as exc:
        _logger.warning("Failed to update job execution metadata for job %s: %s", getattr(job, 'id', '?'), exc)
