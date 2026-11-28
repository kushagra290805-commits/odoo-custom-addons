# -*- coding: utf-8 -*-
"""
Provider Execution Policy

Responsible for retries, timeout policy, circuit breaking, and HTTP failure classification.
Independent of structural provider health.
"""
from odoo import models, api
import requests
import time
import logging
from typing import Callable, Dict, Any
from .ai_execution_context import AIExecutionContext

_logger = logging.getLogger(__name__)


class RateLimitException(Exception):
    """Specific exception to indicate provider rate limits (429)."""
    pass

class CircuitBreakerOpenException(Exception):
    """Specific exception to indicate provider circuit breaker is open."""
    pass


# Global transient dictionary for circuit breakers (clears on restart).
# Maps provider_key -> {'failures': int, 'next_attempt_at': float}
_CIRCUIT_BREAKERS = {}


class ProviderExecutionPolicy(models.AbstractModel):
    _name = 'nexora.provider_execution_policy'
    _description = 'AI Provider Execution Policy & Circuit Breaker'

    def _is_circuit_open(self, provider_key: str) -> bool:
        cb = _CIRCUIT_BREAKERS.get(provider_key)
        if not cb:
            return False
        
        # If open, check cooldown (e.g. 60 seconds)
        if cb['failures'] >= 3:
            if time.time() < cb['next_attempt_at']:
                return True
            else:
                # Half-open: allow one request through to test
                pass
        return False
        
    def _record_success(self, provider_key: str):
        if provider_key in _CIRCUIT_BREAKERS:
            del _CIRCUIT_BREAKERS[provider_key]
            
    def _record_failure(self, provider_key: str):
        cb = _CIRCUIT_BREAKERS.get(provider_key, {'failures': 0, 'next_attempt_at': 0})
        cb['failures'] += 1
        # Cooldown of 60 seconds when tripped
        if cb['failures'] >= 3:
            cb['next_attempt_at'] = time.time() + 60
        _CIRCUIT_BREAKERS[provider_key] = cb


    @api.model
    def execute(self, ctx: AIExecutionContext, fn: Callable) -> Dict[str, Any]:
        """
        Execute an external HTTP call governed by retry policies and circuit breakers.
        fn should accept (timeout: int) and return the provider's text response and token usage dict.
        """
        provider_key = ctx.provider

        if self._is_circuit_open(provider_key):
            _logger.warning("Circuit breaker OPEN for provider: %s", provider_key)
            raise CircuitBreakerOpenException(f"Circuit breaker is open for {provider_key}")

        last_error = None
        retries = ctx.retries
        timeout = ctx.timeout

        for attempt in range(1, retries + 2):
            start = time.time()
            retry_delay = None
            try:
                # Delegate to the adapter logic to make the request
                result = fn(timeout)
                self._record_success(provider_key)

                raw_prompt = result.get('prompt_tokens')
                raw_completion = result.get('completion_tokens')
                raw_total = result.get('total_tokens', result.get('token_usage'))

                has_usage = (raw_prompt is not None or raw_completion is not None or raw_total is not None) and result.get('usage_source') != 'unavailable'
                if has_usage:
                    prompt_tokens = int(raw_prompt or 0) if raw_prompt is not None else None
                    completion_tokens = int(raw_completion or 0) if raw_completion is not None else None
                    if raw_total is not None:
                        total_tokens = int(raw_total)
                    elif prompt_tokens is not None and completion_tokens is not None:
                        total_tokens = prompt_tokens + completion_tokens
                    else:
                        total_tokens = prompt_tokens or completion_tokens or 0
                    usage_source = result.get('usage_source') or 'provider_reported'
                else:
                    prompt_tokens = None
                    completion_tokens = None
                    total_tokens = None
                    usage_source = 'unavailable'

                out = {
                    'response': result.get('response', ''),
                    'token_usage': total_tokens,
                    'prompt_tokens': prompt_tokens,
                    'completion_tokens': completion_tokens,
                    'total_tokens': total_tokens,
                    'cost': float(result.get('cost', 0.0) or 0.0),
                    'finish_reason': result.get('finish_reason'),
                    # Opaque observed identifier only; no billing equivalence.
                    'provider_response_id': result.get('provider_response_id'),
                    'usage_source': usage_source,
                    'execution_time': round(time.time() - start, 3),
                    'error': None,
                    'http_status': 200,
                    'retry_count': attempt - 1,
                    'failure_classification': None,
                }
                if result.get('provider'):
                    out['provider'] = result['provider']
                if result.get('model'):
                    out['model'] = result['model']
                if result.get('reported_model'):
                    out['reported_model'] = result['reported_model']
                return out

            except requests.exceptions.HTTPError as e:
                status = e.response.status_code if e.response else 500
                latency = round(time.time() - start, 3)

                if status in (401, 403, 404):
                    # Fail immediately
                    self._record_failure(provider_key)
                    _logger.error("Execution Policy: %s returned %s. Aborting.", provider_key, status)
                    return self._build_error(e, latency, attempt - 1, status, 'AUTH_OR_CONFIG_ERROR')

                elif status == 429:
                    # Phase 47.23 (ADR-0075): transient rate limits get a
                    # bounded backoff (honoring Retry-After when present,
                    # capped) before the canonical RateLimitException ->
                    # CostRouter fallback semantics take over. Bounded by
                    # ctx.retries — never an infinite retry loop.
                    last_error = e
                    _logger.warning(
                        "Execution Policy: %s returned 429 Rate Limit (attempt %s/%s).",
                        provider_key, attempt, retries + 1)
                    if attempt <= retries:
                        retry_after = None
                        if e.response is not None:
                            try:
                                retry_after = float(e.response.headers.get('Retry-After'))
                            except (TypeError, ValueError):
                                retry_after = None
                        retry_delay = retry_after if retry_after is not None \
                            else min(2 ** attempt, 10)
                        retry_delay = max(0.5, min(float(retry_delay), 30.0))
                        # Fall through to the shared bounded sleep below.
                    else:
                        # Exhausted: record once and preserve the legacy
                        # RateLimitException contract (CostRouter fallback).
                        self._record_failure(provider_key)
                        raise RateLimitException("Provider rate limit reached after bounded retries.")

                elif status >= 500:
                    # Server Error -> Exponential backoff
                    last_error = e
                    _logger.warning("Execution Policy: %s returned %s. Retrying...", provider_key, status)

            except requests.exceptions.ReadTimeout as e:
                # ReadTimeout -> Standard retry + circuit breaker
                latency = round(time.time() - start, 3)
                last_error = e
                self._record_failure(provider_key)
                _logger.warning("Execution Policy: %s ReadTimeout (timeout=%s). Retrying...", provider_key, timeout)

            except Exception as e:
                # Unknown network failure
                latency = round(time.time() - start, 3)
                last_error = e
                self._record_failure(provider_key)
                _logger.warning("Execution Policy: %s Unexpected error: %s", provider_key, str(e))

            if attempt <= retries:
                time.sleep(retry_delay if retry_delay is not None else min(2 ** attempt, 10))

        # All retries exhausted
        self._record_failure(provider_key)
        return self._build_error(last_error, round(time.time() - start, 3), retries, 500, 'RETRIES_EXHAUSTED')
        
    def _build_error(self, exc: Exception, latency: float, retry_count: int, status: int, classification: str) -> Dict[str, Any]:
        return {
            'response': '',
            'token_usage': None,
            'prompt_tokens': None,
            'completion_tokens': None,
            'total_tokens': None,
            'cost': 0.0,
            'cost_source': 'untracked',
            'usage_source': 'unavailable',
            'execution_time': latency,
            'error': str(exc),
            'http_status': status,
            'retry_count': retry_count,
            'failure_classification': classification
        }

