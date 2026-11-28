# -*- coding: utf-8 -*-
"""
Phase 56 Unit Tests: AI Execution Integrity, Model Attribution & Token Accounting.
Verifies:
1. Robust JSON extraction and truncation detection (inner braces, unclosed markdown fences, finish_reason='length').
2. Failure categorization (truncated_json, malformed_json, schema_validation_error).
3. Job metadata truthful recording (requested vs executed, role, tokens, cost).
4. Provider execution policy token/cost preservation (no stripping).
5. OpenAI/AIcredits adapter rate normalization (USD per 1k tokens).
6. Cost router role-aware model resolution (Executor vs Supervisor).
"""

import sys
import json
import unittest
from types import SimpleNamespace, MethodType
from unittest.mock import MagicMock

sys.path.insert(0, r'D:\ODOO\community\odoo')
from odoo.tools import config
from odoo.modules import module

config.parse_config(['-c', r'D:\ODOO\configs\dev.conf'])
module.initialize_sys_path()

from odoo.addons.nexora_studio.services.generation.stages.json_utils import (
    extract_and_parse_json_object,
    is_likely_truncated,
    update_job_execution_metadata,
)
from odoo.addons.nexora_studio.services.ai.generic_openai_adapter import GenericOpenAIAdapter
from odoo.addons.nexora_studio.services.ai.provider_execution_policy import ProviderExecutionPolicy
from odoo.addons.nexora_studio.services.ai.cost_router import CostRouter
from odoo.addons.nexora_studio.services.ai.ai_execution_context import AIExecutionContext


class TestPhase56ExecutionIntegrity(unittest.TestCase):

    def test_extract_and_parse_pure_json(self):
        raw = '{"schema_version": "1.0", "name": "Blueprint", "stages": [{"id": "s1"}]}'
        parsed, err, cat = extract_and_parse_json_object(raw)
        self.assertIsNone(err)
        self.assertIsNone(cat)
        self.assertEqual(parsed.get('schema_version'), '1.0')
        self.assertEqual(parsed.get('name'), 'Blueprint')

    def test_extract_and_parse_markdown_fenced(self):
        raw = 'Here is the plan:\n```json\n{"schema_version": "1.0", "pages": ["home", "about"]}\n```\nHope this helps!'
        parsed, err, cat = extract_and_parse_json_object(raw)
        self.assertIsNone(err)
        self.assertIsNone(cat)
        self.assertEqual(parsed.get('pages'), ['home', 'about'])

    def test_inner_brace_not_prematurely_sliced(self):
        # Crucial test for the bug that broke planning before Phase 56:
        # An inner object has `{}` which was previously treated as the outer `rfind('}')` when truncated or formatted.
        raw = (
            '{\n'
            '  "schema_version": "1.0",\n'
            '  "execution_graph": {\n'
            '    "stages": [\n'
            '      {"id": "stage_1", "inputs": {}, "outputs": {}}\n'
            '    ]\n'
            '  },\n'
            '  "pages": ["/home", "/contact"]\n'
            '}'
        )
        parsed, err, cat = extract_and_parse_json_object(raw)
        self.assertIsNone(err)
        self.assertIsNone(cat)
        self.assertEqual(len(parsed['execution_graph']['stages']), 1)
        self.assertEqual(parsed['pages'], ['/home', '/contact'])

    def test_detect_truncation_via_finish_reason(self):
        raw = '{"schema_version": "1.0", "pages": ["/home"'
        parsed, err, cat = extract_and_parse_json_object(raw, finish_reason='length')
        self.assertIsNone(parsed)
        self.assertEqual(cat, 'truncated_json')
        self.assertIn('truncated', err.lower())

    def test_detect_truncation_via_unclosed_braces(self):
        raw = '{"schema_version": "1.0", "execution_graph": {"stages": [{"id": "s1", "inputs": {'
        is_trunc = is_likely_truncated(raw)
        self.assertTrue(is_trunc)

    def test_schema_validation_requirement(self):
        raw = '{"wrong_key": "val"}'
        parsed, err, cat = extract_and_parse_json_object(raw, required_keys=['schema_version', 'execution_graph'])
        self.assertIsNone(parsed)
        self.assertEqual(cat, 'schema_validation_error')
        self.assertIn('missing required keys', err.lower())

    def test_update_job_execution_metadata(self):
        job = MagicMock()
        job.metadata_json = json.dumps({
            'requested_provider': 'ai_credits',
            'requested_model': 'openai/gpt-5.6-luna',
            'execution_role': 'executor',
        })

        telemetry = {
            'provider': 'ai_credits',
            'model': 'openai/gpt-5.6-luna',
            'prompt_tokens': 1200,
            'completion_tokens': 850,
            'total_tokens': 2050,
            'cost': 0.00126,
            'retry_count': 1,
            'fallback_occurred': False,
        }

        update_job_execution_metadata(
            job,
            stage_code='planner_blueprint',
            response=telemetry,
            execution_role='executor',
            stage_retries=1
        )

        saved = json.loads(job.metadata_json)
        self.assertEqual(saved['executed_provider'], 'ai_credits')
        self.assertEqual(saved['executed_model'], 'openai/gpt-5.6-luna')
        self.assertEqual(saved['prompt_tokens'], 1200)
        self.assertEqual(saved['completion_tokens'], 850)
        self.assertEqual(saved['total_tokens'], 2050)
        self.assertEqual(saved['cost_usd'], 0.00126)
        self.assertEqual(saved['execution_role'], 'executor')
        self.assertEqual(saved['retry_count'], 2)

    def test_adapter_rate_normalization(self):
        mock_self = SimpleNamespace()
        # AIcredits provides input_cost_per_token and output_cost_per_token in USD
        raw_model = {
            'id': 'openai/gpt-5.6-luna',
            'name': 'GPT-5.6 Luna',
            'pricing': {
                'input_cost_per_token': 0.0000002,
                'output_cost_per_token': 0.0000012,
            },
            'context_length': 128000,
        }
        normalized = GenericOpenAIAdapter._normalize_model_data(mock_self, raw_model)
        self.assertAlmostEqual(normalized['price_prompt'], 0.0002, places=6)
        self.assertAlmostEqual(normalized['price_completion'], 0.0012, places=6)
        self.assertEqual(normalized['id'], 'openai/gpt-5.6-luna')

    def test_provider_execution_policy_preserves_tokens_and_cost(self):
        env = MagicMock()
        policy = SimpleNamespace(
            env=env,
            _is_circuit_open=lambda k: False,
            _record_success=lambda k: None,
            _record_failure=lambda k: None,
        )
        policy.execute = MethodType(ProviderExecutionPolicy.execute, policy)

        mock_response = {
            'response': '{"schema_version": "1.0"}',
            'token_usage': 1500,
            'prompt_tokens': 900,
            'completion_tokens': 600,
            'cost': 0.0009,
            'finish_reason': 'stop',
            'usage_source': 'provider_reported',
            'provider': 'ai_credits',
            'model': 'openai/gpt-5.6-luna',
            'error': None,
        }

        context = MagicMock()
        context.provider = 'ai_credits'
        context.task_type = 'planning_execution'
        context.timeout = 60
        context.retries = 0

        result = policy.execute(context, lambda timeout: mock_response)

        self.assertEqual(result.get('response'), '{"schema_version": "1.0"}')
        self.assertEqual(result.get('prompt_tokens'), 900)
        self.assertEqual(result.get('completion_tokens'), 600)
        self.assertEqual(result.get('total_tokens'), 1500)
        self.assertEqual(result.get('cost'), 0.0009)
        self.assertEqual(result.get('finish_reason'), 'stop')
        self.assertEqual(result.get('model'), 'openai/gpt-5.6-luna')

    def test_cost_router_supervisor_vs_executor_resolution(self):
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

        ctx_sup_eval = AIExecutionContext(
            capability='supervisor_evaluate',
            correlation_metadata={'execution_role': 'supervisor'}
        )
        res_sup_eval = router.resolve_provider(ctx_sup_eval, adapters_by_key)
        self.assertEqual(res_sup_eval.selected_provider, 'ai_credits')
        self.assertEqual(res_sup_eval.selected_model, 'openai/gpt-5.6-sol')

        # 2. Planning and code generation tasks route to default model (GPT-5.6 Luna)
        ctx_exec = AIExecutionContext(
            capability='planner_execution',
            correlation_metadata={'execution_role': 'executor'}
        )
        res_exec = router.resolve_provider(ctx_exec, adapters_by_key)
        self.assertEqual(res_exec.selected_provider, 'ai_credits')
        self.assertEqual(res_exec.selected_model, 'openai/gpt-5.6-luna')

        ctx_code = AIExecutionContext(
            capability='code_generation',
            correlation_metadata={'execution_role': 'executor'}
        )
        res_code = router.resolve_provider(ctx_code, adapters_by_key)
        self.assertEqual(res_code.selected_provider, 'ai_credits')
        self.assertEqual(res_code.selected_model, 'openai/gpt-5.6-luna')


if __name__ == '__main__':
    unittest.main(verbosity=2)
