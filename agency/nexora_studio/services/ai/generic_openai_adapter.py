# -*- coding: utf-8 -*-
"""
Generic OpenAI-Compatible Adapter — works with any provider that exposes
the standard /v1/chat/completions endpoint (LM Studio, vLLM, etc.).
"""
from odoo import models
import logging

_logger = logging.getLogger(__name__)


class GenericOpenAIAdapter(models.AbstractModel):
    _name = 'nexora.ai_adapter.generic_openai'
    _inherit = 'nexora.ai_adapter_base'
    _description = 'Generic OpenAI-Compatible AI Provider Adapter'

    def get_provider_name(self):
        return 'generic_openai'

    def get_display_name(self):
        return 'Generic OpenAI-Compatible'

    def get_provider_metadata(self):
        return {
            'name': 'Generic OpenAI-Compatible',
            'key': 'generic_openai',
            'required_config': ['base_url', 'timeout'],
            'default_base_url': 'http://localhost:8000/v1',
            'supports_catalog_sync': True,
        }

    def is_available(self, provider_input=None, credentials=None):
        """Configuration-sufficiency availability check (NO network probe).

        The CostRouter calls this on every request, so it must stay cheap:
        a provider is available when its configuration is sufficient for
        execution — a credential exists and a base URL is resolvable from
        the explicit configuration or the adapter's own default endpoint.

        Real reachability is verified separately by health_check /
        run_diagnostics, never here.
        """
        if credentials is None and provider_input is None:
            return False
        if credentials is None and provider_input is not None:
            credentials = {
                'api_key': provider_input.api_key,
                'base_url': provider_input.base_url,
            }
        api_key = (credentials or {}).get('api_key') or ''
        base_url = (credentials or {}).get('base_url') or ''
        if not api_key:
            return False
        if not base_url:
            # Fall back to this adapter's legitimate default endpoint.
            base_url = self.get_provider_metadata().get('default_base_url') or ''
        return bool(base_url)

    def run_diagnostics(self, provider_input):
        """Ping the base_url or /models just for reachability."""
        import time
        ep = provider_input.base_url.rstrip('/')
        start = time.time()
        try:
            r = self._http_get(f'{ep}/models', provider_input, timeout=5)
            # Even if it returns 401, the server is reachable
            return {
                'connectivity_state': 'reachable',
                'latency_ms': (time.time() - start) * 1000
            }
        except Exception as e:
            if 'Timeout' in str(type(e)):
                return {'connectivity_state': 'unreachable', 'error': 'Endpoint unreachable or timed out'}
            return {'connectivity_state': 'unreachable', 'error': str(e)}

    def authenticate(self, provider_input):
        """For generic OpenAI, we hit /models and explicitly check for 401/403. If 200, we must do a dummy completion to prove auth since /models might be public."""
        ep = provider_input.base_url.rstrip('/')
        try:
            r = self._http_get(f'{ep}/models', provider_input, timeout=5)
            if r.status_code in [401, 403]:
                return {'authentication_state': 'failed', 'error': f'HTTP {r.status_code}: Unauthorized'}
                
            # If 200, it might be public. Let's do a dummy completion
            payload = {
                'model': 'dummy',
                'messages': [{'role': 'user', 'content': 'test'}],
                'max_tokens': 1
            }
            r_chat = self._http_post(f'{ep}/chat/completions', provider_input, json=payload, timeout=5)
            if r_chat.status_code in [401, 403]:
                return {'authentication_state': 'failed', 'error': 'Authentication failed on /chat/completions'}
                
            # If it returns 404 (model not found), that means auth passed but model doesn't exist, which is fine!
            return {'authentication_state': 'authenticated'}
        except Exception as e:
            return {'authentication_state': 'failed', 'error': str(e)}

    def fetch_catalog(self, provider_input):
        ep = provider_input.base_url
        if ep:
            ep = ep.rstrip('/')
        if not ep:
            return []
        try:
            r = self._http_get(f'{ep}/models', provider_input, timeout=10)
            r.raise_for_status()
            
            data = r.json().get('data', [])
            return [self._normalize_model_data(m) for m in data]
        except Exception as e:
            if 'RequestException' in str(type(e)) or 'HTTPError' in str(type(e)):
                _logger.error("Error fetching catalog from %s: %s", ep, e)
                raise
            _logger.error("Unexpected error parsing catalog from %s: %s", ep, e)
            raise
            
    def _normalize_model_data(self, m_data):
        """
        Normalize OpenAI-compatible /models response (including AIcredits rich model metadata).
        Converts per-token USD rates (input_cost_per_token / output_cost_per_token)
        into USD per 1k tokens to match nexora.ai_model_catalog.price_prompt / price_completion.
        """
        pricing = m_data.get('pricing') if isinstance(m_data.get('pricing'), dict) else {}

        # Priority 1: explicit USD/1k fields if provided
        price_prompt = float(m_data.get('price_prompt') or 0.0)
        price_completion = float(m_data.get('price_completion') or 0.0)

        # Priority 2: per-token cost fields (used by AIcredits / LiteLLM-compatible gateways)
        raw_in = m_data.get('input_cost_per_token') if m_data.get('input_cost_per_token') is not None else pricing.get('input_cost_per_token')
        raw_out = m_data.get('output_cost_per_token') if m_data.get('output_cost_per_token') is not None else pricing.get('output_cost_per_token')
        if price_prompt == 0.0 and raw_in is not None:
            try:
                price_prompt = float(raw_in or 0.0) * 1000.0
            except (TypeError, ValueError):
                price_prompt = 0.0
        if price_completion == 0.0 and raw_out is not None:
            try:
                price_completion = float(raw_out or 0.0) * 1000.0
            except (TypeError, ValueError):
                price_completion = 0.0

        # Priority 3: OpenRouter-style pricing dict (per-token USD)
        if price_prompt == 0.0 and pricing.get('prompt') is not None:
            try:
                price_prompt = float(pricing.get('prompt') or 0.0) * 1000.0
            except (TypeError, ValueError):
                price_prompt = 0.0
        if price_completion == 0.0 and pricing.get('completion') is not None:
            try:
                price_completion = float(pricing.get('completion') or 0.0) * 1000.0
            except (TypeError, ValueError):
                price_completion = 0.0

        max_out = (
            m_data.get('max_output_tokens')
            or m_data.get('max_completion_tokens')
            or m_data.get('max_tokens')
            or 4096
        )

        return {
            'id': m_data.get('id'),
            'name': m_data.get('name') or m_data.get('id'),
            'context_length': m_data.get('context_length') or m_data.get('max_input_tokens') or 4096,
            'max_output_tokens': int(max_out),
            'supports_streaming': True,
            'supports_tool_calling': bool(m_data.get('supports_function_calling') or m_data.get('supports_tool_calling', False)),
            'supports_vision': bool(m_data.get('supports_vision', False)),
            'supports_json': bool(m_data.get('supports_response_schema') or m_data.get('supports_json', False)),
            'supports_reasoning': bool(m_data.get('supports_reasoning', False)),
            'supports_embeddings': str(m_data.get('mode') or '').lower() == 'embedding',
            'price_prompt': round(price_prompt, 8),
            'price_completion': round(price_completion, 8),
        }

    def list_models(self, credentials=None):
        catalog = self.fetch_catalog(credentials)
        return [m['id'] for m in catalog]


    def _review_aicredits_preview_image(self, provider_input, prompt, png_bytes, *, timeout=45):
        """One explicit Supervisor request; the service owns image provenance."""
        import base64
        import requests

        expected_base = 'https://api.aicredits.in/v1'
        model = 'openai/gpt-6.2-sol'
        if (provider_input.base_url or '').rstrip('/') != expected_base or not provider_input.api_key:
            raise ValueError('AIcredits Supervisor endpoint or credential unavailable.')
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 16000:
            raise ValueError('Invalid preview review prompt.')
        if (type(png_bytes) is not bytes or not png_bytes.startswith(b'\x89PNG\r\n\x1a\n')
                or len(png_bytes) < 33 or len(png_bytes) > 4 * 1024 * 1024):
            raise ValueError('Expected a bounded PNG capture.')
        data_url = 'data:image/png;base64,' + base64.b64encode(png_bytes).decode('ascii')
        payload = {
            'model': model,
            'messages': [{'role': 'user', 'content': [
                {'type': 'text', 'text': prompt},
                {'type': 'image_url', 'image_url': {'url': data_url}},
            ]}],
            'stream': False,
            'max_completion_tokens': 768,
        }

        # No redirects, alternative model list, or automatic repeat after a timeout.
        # Never include provider error bodies or request images in normal telemetry.
        try:
            response = requests.post(
                expected_base + '/chat/completions',
                headers={'Authorization': 'Bearer ' + provider_input.api_key},
                json=payload, timeout=timeout, allow_redirects=False,
            )
        except requests.RequestException:
            raise ValueError('AIcredits Supervisor request did not complete.') from None
        if response.status_code != 200:
            raise ValueError(f'AIcredits Supervisor returned HTTP {response.status_code}.')
        try:
            result = response.json()
            reported = result.get('model')
            served = response.headers.get('X-Model-Used', reported)
            accepted = (model, 'gpt-6.2-sol')
            if (reported not in accepted or served not in accepted
                    or response.headers.get('X-Redirected-From')):
                raise ValueError()
            choice = result['choices'][0]
            answer = choice['message']['content']
            if choice.get('finish_reason') != 'stop' or not isinstance(answer, str) or not answer.strip():
                raise ValueError()
        except (ValueError, TypeError, KeyError, AttributeError, IndexError):
            raise ValueError('AIcredits did not return a complete GPT-6.2 Sol review.') from None
        return {'provider': 'ai_credits', 'model': model, 'response': answer}

    def chat_completion(self, messages, credentials=None, model=None, temperature=0.7,
                        max_tokens=4096, json_mode=False, timeout=120,
                        retries=2):
        provider_input = self.resolve_provider_input(credentials=credentials)
        ep = provider_input.base_url.rstrip('/') if provider_input.base_url else None
        if not ep:
            return {
                'provider': 'generic_openai', 'model': '', 'prompt': '',
                'response': '', 'token_usage': None, 'prompt_tokens': None, 'completion_tokens': None, 'total_tokens': None, 'usage_source': 'unavailable',
                'execution_time': 0, 'error': 'Generic OpenAI endpoint not configured',
            }
            
        if not model:
            return {
                'provider': 'generic_openai', 'model': '', 'prompt': '',
                'response': '', 'token_usage': None, 'prompt_tokens': None, 'completion_tokens': None, 'total_tokens': None, 'usage_source': 'unavailable',
                'execution_time': 0, 'error': 'No model specified for execution.',
            }
            
        prompt_text = '\n'.join(m.get('content', '') for m in messages)

        payload = {
            'model': model,
            'messages': messages,
            'temperature': temperature,
            'max_tokens': max_tokens,
        }
        if json_mode:
            payload['response_format'] = {'type': 'json_object'}
            
        r = self._http_post(
            f'{ep}/chat/completions',
            provider_input, json=payload, timeout=timeout
        )
        r.raise_for_status()
        
        data = r.json()
        choice = data.get('choices', [{}])[0] if data.get('choices') else {}
        usage = data.get('usage') if isinstance(data.get('usage'), dict) else {}
        
        content = choice.get('message', {}).get('content')
        if content is None:
            _logger.error("generic_openai_adapter: provider returned no message content")
            content = ''

        raw_prompt = usage.get('prompt_tokens') if usage.get('prompt_tokens') is not None else usage.get('input_tokens')
        raw_completion = usage.get('completion_tokens') if usage.get('completion_tokens') is not None else usage.get('output_tokens')
        raw_total = usage.get('total_tokens')

        has_usage = bool(usage) and (raw_prompt is not None or raw_completion is not None or raw_total is not None)
        if has_usage:
            prompt_tokens = int(raw_prompt or 0) if raw_prompt is not None else None
            completion_tokens = int(raw_completion or 0) if raw_completion is not None else None
            if raw_total is not None:
                total_tokens = int(raw_total)
            elif prompt_tokens is not None and completion_tokens is not None:
                total_tokens = prompt_tokens + completion_tokens
            else:
                total_tokens = None
            usage_source = 'provider_reported'
        else:
            prompt_tokens = None
            completion_tokens = None
            total_tokens = None
            usage_source = 'unavailable'

        raw_cost = usage.get('cost') if usage.get('cost') is not None else data.get('cost')
        try:
            cost_val = float(raw_cost) if raw_cost is not None else 0.0
        except (TypeError, ValueError):
            cost_val = 0.0

        reported_model = data.get('model') or None

        return {
            'provider': 'generic_openai',
            'model': model,
            'reported_model': reported_model,
            'provider_response_id': data.get('id'),
            'prompt': prompt_text,
            'response': content,
            'finish_reason': choice.get('finish_reason'),
            'token_usage': total_tokens,
            'prompt_tokens': prompt_tokens,
            'completion_tokens': completion_tokens,
            'total_tokens': total_tokens,
            'cost': cost_val,
            'usage_source': usage_source,
            'error': None,
        }
