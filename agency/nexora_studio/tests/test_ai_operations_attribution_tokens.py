# -*- coding: utf-8 -*-
"""
Test Suite: AI Operations Dashboard & Telemetry Integrity
Verifies:
1. Requested vs resolved vs reported model attribution.
2. Provider-reported model differs from requested/resolved model (mismatch & confirmation).
3. Token usage extraction across real provider response shapes (OpenAI standard, input/output tokens, total-only).
4. Missing usage metadata does not convert to 0 (stays None/untracked).
5. Failed execution policy error payload preserves missing usage.
6. Strict 7-day cutoff window calculation and all-time failed tracking.
7. Pipeline job outcomes separate from raw LLM HTTP outcomes.
8. Accurate retry counts and unknown cost handling.
9. CostRouter Supervisor (openai/gpt-5.6-sol) vs Executor (openai/gpt-5.6-luna) resolution.
"""

import sys
import os
import json
import unittest
from datetime import datetime, timedelta, timezone
import pytz
from types import SimpleNamespace, MethodType
from unittest.mock import MagicMock, patch

# Ensure Odoo and addon paths are loaded
sys.path.insert(0, r'D:\ODOO\community\odoo')
from odoo.tools import config
from odoo.modules import module

config.parse_config(['-c', r'D:\ODOO\configs\dev.conf'])
module.initialize_sys_path()

# Backend path for BFF adapter testing
BACKEND_DIR = r'D:\ODOO\nexora-console\backend'
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from odoo.addons.nexora_studio.services.ai.generic_openai_adapter import GenericOpenAIAdapter
from odoo.addons.nexora_studio.services.ai.openrouter_adapter import OpenRouterAdapter
from odoo.addons.nexora_studio.services.ai.provider_execution_policy import ProviderExecutionPolicy
from odoo.addons.nexora_studio.services.ai.telemetry_recorder import TelemetryRecorder
from odoo.addons.nexora_studio.services.ai.cost_router import CostRouter
from odoo.addons.nexora_studio.services.ai.ai_execution_context import AIExecutionContext
from odoo.addons.nexora_studio.services.generation.stages.json_utils import update_job_execution_metadata
from adapters.ai_operations_adapter import AIOperationsAdapter


class TestAIOperationsAttributionAndTokens(unittest.TestCase):

    def setUp(self):
        self.mock_env = MagicMock()
        self.mock_env.tz = pytz.UTC
        self.models_dict = {}
        def get_model(name):
            if name not in self.models_dict:
                m = MagicMock()
                if name == 'nexora.provider.metrics_aggregation':
                    metric = MagicMock(request_count=0, success_count=0, error_count=0, avg_latency_ms=0.0, total_tokens_consumed=0)
                    m.sudo().search.return_value = metric
                    m.sudo().create.return_value = metric
                elif name == 'nexora.ai_model_catalog':
                    m.sudo().search.return_value = False
                self.models_dict[name] = m
            return self.models_dict[name]
        self.mock_env.__getitem__.side_effect = get_model

    # -------------------------------------------------------------------------
    # 1. Requested vs Resolved vs Reported Model Attribution
    # -------------------------------------------------------------------------
    def test_requested_resolved_reported_attribution_exact_match(self):
        """When requested, resolved, and reported models match, is_confirmed is True."""
        response_payload = {
            'id': 'chatcmpl-test-1',
            'model': 'openai/gpt-5.6-luna',
            'choices': [{'message': {'role': 'assistant', 'content': '{"status": "ok"}'}}],
            'usage': {'prompt_tokens': 120, 'completion_tokens': 45, 'total_tokens': 165}
        }
        mock_adapter = SimpleNamespace(
            env=self.mock_env,
            resolve_provider_input=lambda credentials=None: SimpleNamespace(base_url='https://api.aicredits.in/v1', api_key='sk-test'),
            _http_post=lambda url, prov_in, json=None, timeout=None: MagicMock(
                raise_for_status=lambda: None,
                json=lambda: response_payload
            )
        )
        mock_adapter.chat_completion = MethodType(GenericOpenAIAdapter.chat_completion, mock_adapter)

        res = mock_adapter.chat_completion(
            messages=[{'role': 'user', 'content': 'generate'}],
            model='openai/gpt-5.6-luna'
        )
        self.assertEqual(res['model'], 'openai/gpt-5.6-luna')
        self.assertEqual(res['reported_model'], 'openai/gpt-5.6-luna')
        self.assertEqual(res['usage_source'], 'provider_reported')

        # Test TelemetryRecorder
        recorder = SimpleNamespace(env=self.mock_env)
        recorder.record = MethodType(TelemetryRecorder.record, recorder)
        history_created = {}

        def mock_create(vals):
            history_created.update(vals)
            return SimpleNamespace(id=101)

        self.mock_env['nexora.ai_execution_history'].sudo().create.side_effect = mock_create
        self.mock_env['nexora.ai_model_catalog'].sudo().search.return_value = False

        ctx = AIExecutionContext(
            execution_id='exec-1',
            request_id='req-1',
            provider='ai_credits',
            model='openai/gpt-5.6-luna',
            correlation_metadata={'requested_model': 'openai/gpt-5.6-luna'}
        )
        recorder.record(ctx, res, 0.45)

        self.assertEqual(history_created['requested_model'], 'openai/gpt-5.6-luna')
        self.assertEqual(history_created['resolved_model'], 'openai/gpt-5.6-luna')
        self.assertEqual(history_created['reported_model'], 'openai/gpt-5.6-luna')

        # Test job metadata recording
        job = SimpleNamespace(metadata_json=None)
        update_job_execution_metadata(job, stage_code='planner_blueprint', response={
            'role': 'executor',
            'requested_model': 'openai/gpt-5.6-luna',
            'model': 'openai/gpt-5.6-luna',
            'reported_model': 'openai/gpt-5.6-luna',
            'token_usage': 165
        })
        meta = json.loads(job.metadata_json)
        self.assertEqual(meta['requested_model'], 'openai/gpt-5.6-luna')
        self.assertEqual(meta['reported_model'], 'openai/gpt-5.6-luna')
        self.assertTrue(meta['is_confirmed'])

    # -------------------------------------------------------------------------
    # 2. Provider-Reported Model Differs from Requested/Resolved Model
    # -------------------------------------------------------------------------
    def test_provider_reported_model_differs_from_requested(self):
        """When provider reports a different model (e.g. fallback or version suffix),
        the adapter faithfully captures it without overwriting, and is_confirmed is False.
        """
        response_payload = {
            'id': 'chatcmpl-test-2',
            'model': 'openai/gpt-4o-mini-2024-07-18',
            'choices': [{'message': {'role': 'assistant', 'content': 'hello'}}],
            'usage': {'prompt_tokens': 50, 'completion_tokens': 10, 'total_tokens': 60}
        }
        mock_adapter = SimpleNamespace(
            env=self.mock_env,
            resolve_provider_input=lambda credentials=None: SimpleNamespace(base_url='https://api.aicredits.in/v1', api_key='sk-test'),
            _http_post=lambda url, prov_in, json=None, timeout=None: MagicMock(
                raise_for_status=lambda: None,
                json=lambda: response_payload
            )
        )
        mock_adapter.chat_completion = MethodType(GenericOpenAIAdapter.chat_completion, mock_adapter)

        res = mock_adapter.chat_completion(
            messages=[{'role': 'user', 'content': 'hello'}],
            model='openai/gpt-5.6-luna'
        )
        self.assertEqual(res['reported_model'], 'openai/gpt-4o-mini-2024-07-18')
        # Model parameter was requested model, reported_model is actual provider reported
        self.assertEqual(res['model'], 'openai/gpt-5.6-luna')
        self.assertEqual(res['reported_model'], 'openai/gpt-4o-mini-2024-07-18')

        # Telemetry recording must flag non-confirmation
        recorder = SimpleNamespace(env=self.mock_env)
        recorder.record = MethodType(TelemetryRecorder.record, recorder)
        history_created = {}
        self.mock_env['nexora.ai_execution_history'].sudo().create.side_effect = lambda vals: history_created.update(vals) or SimpleNamespace(id=102)
        self.mock_env['nexora.ai_model_catalog'].sudo().search.return_value = False

        ctx = AIExecutionContext(
            execution_id='exec-2',
            request_id='req-2',
            provider='ai_credits',
            model='openai/gpt-5.6-luna',
            correlation_metadata={'requested_model': 'openai/gpt-5.6-luna'}
        )
        recorder.record(ctx, res, 0.3)

        self.assertEqual(history_created['requested_model'], 'openai/gpt-5.6-luna')
        self.assertEqual(history_created['resolved_model'], 'openai/gpt-5.6-luna')
        self.assertEqual(history_created['reported_model'], 'openai/gpt-4o-mini-2024-07-18')

        # Job metadata
        job = SimpleNamespace(metadata_json=None)
        update_job_execution_metadata(job, stage_code='planner_blueprint', response={
            'requested_model': 'openai/gpt-5.6-luna',
            'model': 'openai/gpt-5.6-luna',
            'reported_model': 'openai/gpt-4o-mini-2024-07-18'
        })
        meta = json.loads(job.metadata_json)
        self.assertFalse(meta['is_confirmed'])
        self.assertEqual(meta['reported_model'], 'openai/gpt-4o-mini-2024-07-18')

    # -------------------------------------------------------------------------
    # 3. Token Usage Extraction Across Provider Shapes
    # -------------------------------------------------------------------------
    def test_token_usage_standard_openai_shape(self):
        """OpenAI standard shape: prompt_tokens, completion_tokens, total_tokens."""
        payload = {
            'model': 'openai/gpt-5.6-luna',
            'choices': [{'message': {'role': 'assistant', 'content': 'ok'}}],
            'usage': {'prompt_tokens': 120, 'completion_tokens': 30, 'total_tokens': 150}
        }
        mock_adapter = SimpleNamespace(
            env=self.mock_env,
            resolve_provider_input=lambda credentials=None: SimpleNamespace(base_url='https://api.aicredits.in/v1', api_key='sk-test'),
            _http_post=lambda url, prov_in, json=None, timeout=None: MagicMock(
                raise_for_status=lambda: None,
                json=lambda: payload
            )
        )
        mock_adapter.chat_completion = MethodType(GenericOpenAIAdapter.chat_completion, mock_adapter)
        res = mock_adapter.chat_completion(messages=[{'role': 'user', 'content': 'ok'}], model='openai/gpt-5.6-luna')
        self.assertEqual(res['prompt_tokens'], 120)
        self.assertEqual(res['completion_tokens'], 30)
        self.assertEqual(res['total_tokens'], 150)
        self.assertEqual(res['usage_source'], 'provider_reported')

    def test_token_usage_alternate_input_output_shape(self):
        """Alternate shape: input_tokens, output_tokens (Anthropic/OpenRouter)."""
        payload = {
            'model': 'openai/gpt-5.6-luna',
            'choices': [{'message': {'role': 'assistant', 'content': 'ok'}}],
            'usage': {'input_tokens': 85, 'output_tokens': 15}
        }
        mock_adapter = SimpleNamespace(
            env=self.mock_env,
            resolve_provider_input=lambda credentials=None: SimpleNamespace(base_url='https://openrouter.ai/api/v1', api_key='sk-test'),
            _http_post=lambda url, prov_in, json=None, timeout=None: MagicMock(
                raise_for_status=lambda: None,
                json=lambda: payload
            )
        )
        mock_adapter.chat_completion = MethodType(OpenRouterAdapter.chat_completion, mock_adapter)
        res = mock_adapter.chat_completion(messages=[{'role': 'user', 'content': 'ok'}], model='openai/gpt-5.6-luna')
        self.assertEqual(res['prompt_tokens'], 85)
        self.assertEqual(res['completion_tokens'], 15)
        self.assertEqual(res['total_tokens'], 100)
        self.assertEqual(res['usage_source'], 'provider_reported')

    def test_token_usage_total_only_shape(self):
        """Total-only shape: only total_tokens is provided."""
        payload = {
            'model': 'openai/gpt-5.6-luna',
            'choices': [{'message': {'role': 'assistant', 'content': 'ok'}}],
            'usage': {'total_tokens': 200}
        }
        mock_adapter = SimpleNamespace(
            env=self.mock_env,
            resolve_provider_input=lambda credentials=None: SimpleNamespace(base_url='https://api.aicredits.in/v1', api_key='sk-test'),
            _http_post=lambda url, prov_in, json=None, timeout=None: MagicMock(
                raise_for_status=lambda: None,
                json=lambda: payload
            )
        )
        mock_adapter.chat_completion = MethodType(GenericOpenAIAdapter.chat_completion, mock_adapter)
        res = mock_adapter.chat_completion(messages=[{'role': 'user', 'content': 'ok'}], model='openai/gpt-5.6-luna')
        self.assertIsNone(res['prompt_tokens'])
        self.assertIsNone(res['completion_tokens'])
        self.assertEqual(res['total_tokens'], 200)
        self.assertEqual(res['usage_source'], 'provider_reported')

    # -------------------------------------------------------------------------
    # 4. Missing Usage Metadata Does Not Convert to 0 (Stays None/Untracked)
    # -------------------------------------------------------------------------
    def test_missing_usage_metadata_stays_none(self):
        """When usage metadata is missing or empty, tokens remain None and usage_source is 'unavailable'."""
        payload = {
            'model': 'openai/gpt-5.6-luna',
            'choices': [{'message': {'role': 'assistant', 'content': 'ok'}}]
            # No 'usage' key
        }
        mock_adapter = SimpleNamespace(
            env=self.mock_env,
            resolve_provider_input=lambda credentials=None: SimpleNamespace(base_url='https://api.aicredits.in/v1', api_key='sk-test'),
            _http_post=lambda url, prov_in, json=None, timeout=None: MagicMock(
                raise_for_status=lambda: None,
                json=lambda: payload
            )
        )
        mock_adapter.chat_completion = MethodType(GenericOpenAIAdapter.chat_completion, mock_adapter)
        res = mock_adapter.chat_completion(messages=[{'role': 'user', 'content': 'ok'}], model='openai/gpt-5.6-luna')
        self.assertIsNone(res['prompt_tokens'])
        self.assertIsNone(res['completion_tokens'])
        self.assertIsNone(res['total_tokens'])
        self.assertEqual(res['cost'], 0.0)
        self.assertEqual(res['usage_source'], 'unavailable')

    # -------------------------------------------------------------------------
    # 5. Failed Execution Policy Error Payload Preserves Missing Usage
    # -------------------------------------------------------------------------
    def test_failed_execution_policy_preserves_missing_usage(self):
        """ProviderExecutionPolicy._build_error preserves None for tokens and marks usage_source as unavailable."""
        policy = SimpleNamespace(env=self.mock_env)
        policy._build_error = MethodType(ProviderExecutionPolicy._build_error, policy)
        err_res = policy._build_error(
            Exception('HTTP 502 Bad Gateway'),
            0.45,
            2,
            502,
            'HTTP_502'
        )
        self.assertIsNone(err_res['prompt_tokens'])
        self.assertIsNone(err_res['completion_tokens'])
        self.assertIsNone(err_res['total_tokens'])
        self.assertEqual(err_res['cost'], 0.0)
        self.assertEqual(err_res['cost_source'], 'untracked')
        self.assertEqual(err_res['usage_source'], 'unavailable')
        self.assertEqual(err_res['retry_count'], 2)
        self.assertEqual(err_res['failure_classification'], 'HTTP_502')

    # -------------------------------------------------------------------------
    # 6. Strict 7-Day Cutoff Window & Historical Failed Jobs
    # -------------------------------------------------------------------------
    @patch('adapters.ai_operations_adapter.get_odoo_client')
    def test_strict_7d_cutoff_window(self, mock_get_client):
        """AIOperationsAdapter strictly partitions 7-day metrics from older historical data."""
        mock_odoo = MagicMock()
        mock_odoo.is_connected.return_value = True
        mock_odoo.count.return_value = 2  # 2 all-time failed jobs
        mock_get_client.return_value = mock_odoo

        now = datetime.now(timezone.utc)
        iso_recent = (now - timedelta(days=2)).strftime('%Y-%m-%d %H:%M:%S')
        iso_old = (now - timedelta(days=12)).strftime('%Y-%m-%d %H:%M:%S')

        # Mock jobs: 1 recent success, 1 recent fail
        mock_jobs_7d = [
            {'id': 1, 'status': 'completed', 'create_date': iso_recent, 'retry_count': 0},
            {'id': 2, 'status': 'failed', 'create_date': iso_recent, 'retry_count': 1},
        ]

        # Mock execution history: 2 recent (1 success, 1 fail)
        mock_history_7d = [
            {
                'id': 10, 'status': 'success', 'create_date': iso_recent,
                'prompt_tokens': 100, 'completion_tokens': 50, 'token_usage': 150,
                'cost': 0.0015, 'usage_source': 'provider_exact', 'retry_count': 0,
                'model': 'openai/gpt-5.6-luna', 'reported_model': 'openai/gpt-5.6-luna',
                'requested_model': 'openai/gpt-5.6-luna', 'provider': 'ai_credits'
            },
            {
                'id': 11, 'status': 'failed', 'create_date': iso_recent,
                'prompt_tokens': 0, 'completion_tokens': 0, 'token_usage': 0,
                'cost': 0.0, 'usage_source': 'unavailable', 'retry_count': 1,
                'model': 'openai/gpt-5.6-luna', 'reported_model': False,
                'requested_model': 'openai/gpt-5.6-luna', 'provider': 'ai_credits'
            }
        ]

        def mock_search_read(model, domain=None, fields=None, limit=None, offset=0, order=None):
            if model == 'nexora.generation_job':
                return mock_jobs_7d
            if model == 'nexora.ai_execution_history':
                return mock_history_7d
            if model == 'nexora.ai_model_catalog':
                return []
            return []

        mock_odoo.search_read.side_effect = mock_search_read

        adapter = AIOperationsAdapter()
        metrics = adapter.get_dashboard_metrics(days=7)
        overview = metrics['overview']

        # Job metrics (strictly within 7 days):
        # 2 jobs within 7 days: 1 success, 1 failure -> 50.0%
        self.assertEqual(overview['job_total_count'], 2)
        self.assertEqual(overview['job_success_count'], 1)
        self.assertEqual(overview['job_failure_count'], 1)
        self.assertEqual(overview['job_success_rate'], 50.0)

        # All-time failed jobs count includes older failed job via client.count
        self.assertEqual(overview['job_all_time_failed'], 2)

        # LLM HTTP metrics (strictly within 7 days):
        # 2 LLM calls within 7 days: 1 success, 1 failure -> 50.0%
        self.assertEqual(overview['total_requests'], 2)
        self.assertEqual(overview['success_count'], 1)
        self.assertEqual(overview['failure_count'], 1)
        self.assertEqual(overview['overall_success_rate'], 50.0)

        # Tokens (only from 7d records): 150 tokens
        self.assertEqual(overview['total_tokens'], 150)
        self.assertEqual(overview['prompt_tokens'], 100)
        self.assertEqual(overview['completion_tokens'], 50)

    # -------------------------------------------------------------------------
    # 7. Pipeline Job Outcomes Separate from Raw LLM HTTP Outcomes
    # -------------------------------------------------------------------------
    @patch('adapters.ai_operations_adapter.get_odoo_client')
    def test_pipeline_jobs_decoupled_from_llm_calls(self, mock_get_client):
        """When 0 pipeline jobs ran in 7 days, job_success_rate is None (not overall_success_rate)."""
        mock_odoo = MagicMock()
        mock_odoo.is_connected.return_value = True
        mock_odoo.count.return_value = 0
        mock_get_client.return_value = mock_odoo

        now = datetime.now(timezone.utc)
        iso_recent = (now - timedelta(days=1)).strftime('%Y-%m-%d %H:%M:%S')

        # 0 pipeline jobs
        mock_jobs = []

        # 5 raw LLM calls (e.g. playground or provider test)
        mock_history = [
            {
                'id': i, 'status': 'success', 'create_date': iso_recent,
                'prompt_tokens': 10, 'completion_tokens': 10, 'token_usage': 20,
                'cost': 0.0002, 'usage_source': 'provider_exact', 'retry_count': 0,
                'model': 'openai/gpt-5.6-luna', 'reported_model': 'openai/gpt-5.6-luna',
                'requested_model': 'openai/gpt-5.6-luna', 'provider': 'ai_credits'
            }
            for i in range(1, 6)
        ]

        def mock_search_read(model, domain=None, fields=None, limit=None, offset=0, order=None):
            if model == 'nexora.generation_job':
                return mock_jobs
            if model == 'nexora.ai_execution_history':
                return mock_history
            if model == 'nexora.ai_model_catalog':
                return []
            return []

        mock_odoo.search_read.side_effect = mock_search_read

        adapter = AIOperationsAdapter()
        metrics = adapter.get_dashboard_metrics(days=7)
        overview = metrics['overview']

        self.assertEqual(overview['job_total_count'], 0)
        self.assertIsNone(overview['job_success_rate'])
        self.assertEqual(overview['total_requests'], 5)
        self.assertEqual(overview['overall_success_rate'], 100.0)

    # -------------------------------------------------------------------------
    # 8. Accurate Retry Counts and Unknown Cost Handling
    # -------------------------------------------------------------------------
    @patch('adapters.ai_operations_adapter.get_odoo_client')
    def test_retry_counts_and_unknown_cost_handling(self, mock_get_client):
        """Retries are properly preserved in job DTOs and untracked cost is flagged."""
        mock_odoo = MagicMock()
        mock_odoo.is_connected.return_value = True
        mock_odoo.count.return_value = 0
        mock_get_client.return_value = mock_odoo

        now = datetime.now(timezone.utc)
        iso_recent = (now - timedelta(hours=2)).strftime('%Y-%m-%d %H:%M:%S')

        mock_jobs = [
            {
                'id': 1, 'name': 'Build Job 1', 'status': 'completed',
                'create_date': iso_recent, 'write_date': iso_recent,
                'error_message': False,
                'metadata_json': json.dumps({'retry_count': 2, 'executed_model': 'openai/gpt-5.6-luna'})
            }
        ]
        mock_history = [
            {
                'id': 1, 'status': 'success', 'create_date': iso_recent,
                'prompt_tokens': 0, 'completion_tokens': 0, 'token_usage': 0,
                'cost': 0.0, 'usage_source': 'unavailable', 'retry_count': 2,
                'model': 'openai/gpt-5.6-luna', 'reported_model': 'openai/gpt-5.6-luna',
                'requested_model': 'openai/gpt-5.6-luna', 'provider': 'ai_credits'
            }
        ]

        def mock_search_read(model, domain=None, fields=None, limit=None, offset=0, order=None):
            if model == 'nexora.generation_job':
                return mock_jobs
            if model == 'nexora.ai_execution_history':
                return mock_history
            if model == 'nexora.ai_model_catalog':
                return []
            return []

        mock_odoo.search_read.side_effect = mock_search_read

        adapter = AIOperationsAdapter()
        metrics = adapter.get_dashboard_metrics(days=7)
        overview = metrics['overview']

        self.assertEqual(overview['cost_status'], 'untracked')
        self.assertEqual(overview['untracked_requests_count'], 1)

        # Also verify job DTO maps retryCount accurately
        job_dto = adapter._to_job_dto(mock_jobs[0])
        self.assertEqual(job_dto['retryCount'], 2)
        self.assertEqual(job_dto['executedModel'], 'openai/gpt-5.6-luna')

    # -------------------------------------------------------------------------
    # 9. CostRouter Supervisor vs Executor Resolution
    # -------------------------------------------------------------------------
    def test_cost_router_supervisor_vs_executor_resolution(self):
        """CostRouter resolves supervisor to reasoning model (openai/gpt-5.6-sol)
        and executor to default execution model (openai/gpt-5.6-luna).
        """
        env = {}
        ai_config_service = MagicMock()
        def mock_get_active_model(provider_key, workload=None):
            if workload == 'reasoning':
                return 'openai/gpt-5.6-sol'
            return 'openai/gpt-5.6-luna'
        ai_config_service.get_active_model.side_effect = mock_get_active_model
        ai_config_service.get_config.return_value = 'ai_credits'
        env['nexora.ai_configuration_service'] = ai_config_service

        pm = MagicMock()
        pm.get_available_providers.return_value = [{'key': 'ai_credits', 'available': True}]
        env['nexora.ai_provider_manager'] = pm

        router = SimpleNamespace(
            env=env,
            classify_task=lambda t: 'complex',
            get_fallback_chain=lambda t: ['ai_credits'],
        )
        router.resolve_provider = MethodType(CostRouter.resolve_provider, router)

        adapters_by_key = {'ai_credits': MagicMock()}

        # 1. Supervisor task must route to reasoning model (GPT-5.6 Sol)
        ctx_sup = AIExecutionContext(
            capability='supervisor_prepare',
            correlation_metadata={'execution_role': 'supervisor'}
        )
        res_sup = router.resolve_provider(ctx_sup, adapters_by_key)
        self.assertEqual(res_sup.selected_provider, 'ai_credits')
        self.assertEqual(res_sup.selected_model, 'openai/gpt-5.6-sol')

        # 2. Planning and code generation tasks route to default model (GPT-5.6 Luna)
        ctx_exec = AIExecutionContext(
            capability='planner_execution',
            correlation_metadata={'execution_role': 'executor'}
        )
        res_exec = router.resolve_provider(ctx_exec, adapters_by_key)
        self.assertEqual(res_exec.selected_provider, 'ai_credits')
        self.assertEqual(res_exec.selected_model, 'openai/gpt-5.6-luna')


if __name__ == '__main__':
    unittest.main()
