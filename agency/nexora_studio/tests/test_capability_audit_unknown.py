"""Limited F12 metadata regressions: actual AST-extracted owners, mocked I/O.

Run this file directly; importing the historical Odoo test bootstrap is not
needed. All artifacts, runtime IDs and external responses are simulated.
"""
import ast
from abc import ABC, abstractmethod
from contextlib import ExitStack
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from enum import Enum
import json
import hashlib
import logging
from pathlib import Path
import sys
import time
import traceback
import types
from typing import Any, Dict, List, Optional, Tuple
import unittest
from unittest.mock import Mock, patch

ADDON = Path(__file__).resolve().parents[1]
COMMON = dict(dataclass=dataclass, field=field, replace=replace, Enum=Enum,
              Any=Any, Dict=Dict, List=List, Optional=Optional, Tuple=Tuple,
              time=time, datetime=datetime, timezone=timezone, ABC=ABC,
              abstractmethod=abstractmethod, traceback=traceback,
              _logger=logging.getLogger('SIMULATED-F12'))
package = types.ModuleType('f12_offline')
package.__path__ = []
sys.modules[package.__name__] = package


def definitions(relative, name, namespace=None, selected=None):
    """Compile only actual definitions, never application import statements."""
    path = ADDON / relative
    tree = ast.parse(path.read_text(encoding='utf-8'))
    nodes = [n for n in tree.body if isinstance(n, (ast.ClassDef, ast.FunctionDef))
             and (selected is None or n.name in selected)]
    # Redirect only known local dependencies to isolated actual-definition modules.
    aliases = {
        'odoo.addons.nexora_studio.services.generation.engines.content_engine': 'f12_offline.content_engine',
        'odoo.addons.nexora_studio.services.generation.engines.validation_engine': 'f12_offline.validation',
        'review_diagnostics': 'f12_offline.review_diagnostics',
    }
    for node in nodes:
        for child in ast.walk(node):
            if isinstance(child, ast.ImportFrom) and child.module in aliases:
                child.module, child.level = aliases[child.module], 0
    module = types.ModuleType('f12_offline.' + name)
    module.__package__ = package.__name__
    module.__dict__.update(COMMON)
    module.__dict__.update({k: v for k, v in (namespace or {}).items() if not k.startswith('__')})
    sys.modules[module.__name__] = module
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), 'exec'), module.__dict__)
    return module


diagnostics = definitions('services/generation/core/review_diagnostics.py', 'review_diagnostics',
    {'hashlib': hashlib, 'json': json, 'asdict': asdict}, {'artifact_identity'})
models = definitions('services/generation/core/generation_context.py', 'models')
events = definitions('services/generation/events/events.py', 'events')
base = definitions('services/generation/engines/base_engine.py', 'base', vars(models),
                   {'EngineExecutionResult', 'BaseGenerationEngine'})
content = types.ModuleType('f12_offline.content_engine')
content.ContentEngine = types.SimpleNamespace(observable_requirements=Mock(return_value={'passed': True, 'checks': []}))
sys.modules[content.__name__] = content
engine_module = definitions('services/generation/engines/validation_engine.py', 'validation',
    {**vars(models), **vars(base), 'DesignBlueprint': types.SimpleNamespace(from_dict=lambda payload: payload)})
bus_module = definitions('services/generation/events/pipeline_event_bus.py', 'bus',
                        {**vars(events), 'PipelineEventSubscriber': object}, {'PipelineEventBus'})
pipeline_module = definitions('services/generation/pipeline/website_generation_pipeline.py', 'pipeline',
    {**vars(models), **vars(events), 'PipelineEventBus': bus_module.PipelineEventBus},
    {'_bounded_event_metadata', 'WebsiteGenerationPipeline'})


def setUpModule():
    global safety
    safety = ExitStack()
    for target in ('subprocess.Popen', 'subprocess.run', 'subprocess.call',
                   'socket.socket.connect', 'socket.socket.connect_ex', 'socket.socket.bind',
                   'threading.Thread.start', 'os.execve', 'os.kill'):
        safety.enter_context(patch(target, side_effect=AssertionError('Live boundary forbidden in F12 offline checks')))


def tearDownModule():
    safety.close()


class CapabilityAuditUnknownTests(unittest.TestCase):
    def setUp(self):
        self.engine = engine_module.ValidationEngine(Mock())
        self.engine._run_build_acceptance = Mock(return_value={'ran': False, 'skipped': True, 'failed': False})
        self.design = Mock()
        self.design.validate_design.return_value = {'issues': [], 'scores': {}}
        self.runtime = types.SimpleNamespace(env={'nexora.design_orchestrator': self.design},
            metadata=types.SimpleNamespace(session_id='SIMULATED-F12'))
        self.runtime.get_scoped_view = lambda engine_type: self.runtime
        content.ContentEngine.observable_requirements.reset_mock()

    def artifact(self, capabilities=None, goals=None, hierarchy=None, pages=None, metadata=None):
        return models.WebsiteGenerationArtifact(
            requirements=models.RequirementModel(capabilities=['leads'] if capabilities is None else capabilities,
                                                 goals=goals or []),
            architecture=models.ArchitectureModel(component_hierarchy=hierarchy or {}),
            content=models.Content(pages=pages or {}), generation_metadata=metadata or {})

    def assert_unknown(self, artifact):
        issues = []
        result = self.engine._audit_requirements_fulfillment(artifact, issues)
        for row in result['capabilities_audit']:
            self.assertIsNone(row['fulfilled'])
            self.assertIsNot(row['fulfilled'], False)
            self.assertIsNot(row['fulfilled'], True)
        return result, issues

    def test_original_empty_leads_artifact_is_unknown(self):
        result, issues = self.assert_unknown(self.artifact())
        self.assertEqual(result['capabilities_audit'], [{'capability': 'leads', 'fulfilled': None}])
        self.assertEqual(issues, [])

    def test_architecture_content_and_crm_labels_are_not_proof(self):
        artifact = self.artifact(hierarchy={'declared': {'type': 'component', 'module': 'crm', 'capability': 'leads'}},
            pages={'/contact': {'sections': [{'type': 'ContactForm', 'capability': 'leads'}]}})
        result, _ = self.assert_unknown(artifact)
        self.assertEqual(result['capabilities_audit'][0]['capability'], 'leads')

    def test_module_plan_and_installed_labels_do_not_establish_fulfillment(self):
        for state in ('installed', 'uninstalled', 'unknown'):
            with self.subTest(state=state):
                self.assert_unknown(self.artifact(metadata={'module_plan': {'capabilities': ['leads'], 'supported': True},
                    'module_result': {'post_states': {'crm': state}}, 'module_installed': state == 'installed'}))

    def test_unsupported_and_malformed_identifiers_keep_existing_normalization(self):
        entries = ['appointments', 'reviews', None, '', 42, {}, {'claimed': 'leads'}, False, ' leads ']
        result, issues = self.assert_unknown(self.artifact(capabilities=entries))
        self.assertEqual([r['capability'] for r in result['capabilities_audit']],
                         [str(cap or '').strip() for cap in entries])
        self.assertEqual(issues, [])

    def test_malformed_string_collection_is_not_redesigned_or_verified(self):
        result, _ = self.assert_unknown(self.artifact(capabilities='leads'))
        self.assertEqual([r['capability'] for r in result['capabilities_audit']], list('leads'))

    def test_arbitrary_positive_negative_conflicting_claims_are_ignored(self):
        for claim in (True, False, None, {'verified': True}, [{'fulfilled': True}, {'fulfilled': False}]):
            with self.subTest(claim=claim):
                self.assert_unknown(self.artifact(metadata={'capability_evidence': {'leads': claim},
                    'requirements_fulfillment': {'capabilities_audit': [{'capability': 'leads', 'fulfilled': True}]}}))

    def test_execute_preserves_unknown_without_changing_technical_acceptance(self):
        result = self.engine.execute(self.artifact(), self.runtime)
        self.assertTrue(result.success)
        self.assertTrue(result.artifact.validation.passed)
        self.assertEqual(result.artifact.validation.issues, [])
        self.assertIsNone(result.metadata['requirements_fulfillment']['capabilities_audit'][0]['fulfilled'])
        self.assertIsNone(json.loads(json.dumps(result.metadata))['requirements_fulfillment']['capabilities_audit'][0]['fulfilled'])
        self.engine._run_build_acceptance.assert_called_once()

    def test_real_pipeline_metadata_bus_event_and_json_keep_null(self):
        state = models.GenerationState
        bus = bus_module.PipelineEventBus()
        emitted = []
        bus.subscribe(types.SimpleNamespace(handle=emitted.append))
        pipeline = pipeline_module.WebsiteGenerationPipeline.__new__(pipeline_module.WebsiteGenerationPipeline)
        pipeline.registry = {state.PENDING: (self.engine, state.VALIDATION_COMPLETED)}
        pipeline.event_bus = bus
        pipeline.state_manager = types.SimpleNamespace(check_interruption=lambda context_id: False,
            update_progress=lambda context, next_state, percentage, message: context.evolve(state=next_state),
            save_checkpoint=lambda context: None)
        old_audit = {'capabilities_audit': [{'capability': 'removed', 'fulfilled': True}]}
        context = models.GenerationContext(context_id='SIMULATED-F12', artifact=self.artifact(),
                                           metadata={'requirements_fulfillment': old_audit})
        output = pipeline.run(context, self.runtime)
        self.assertIsNone(output.metadata['requirements_fulfillment']['capabilities_audit'][0]['fulfilled'])
        self.assertEqual(output.metadata['requirements_fulfillment']['capabilities_audit'],
                         [{'capability': 'leads', 'fulfilled': None}])
        self.assertIs(context.metadata['requirements_fulfillment']['capabilities_audit'][0]['fulfilled'], True)
        completed = next(event for event in emitted if event.event_type == 'EngineCompleted')
        projected = json.loads(json.dumps(asdict(completed)))
        cap = projected['metadata']['engine_result']['requirements_fulfillment']['capabilities_audit'][0]
        self.assertIsNone(cap['fulfilled'])
        self.assertNotIn('all_capabilities_fulfilled', output.metadata['requirements_fulfillment'])

    def test_page_matching_and_existing_missing_page_warning_unchanged(self):
        result, issues = self.assert_unknown(self.artifact(goals=['Home', 'Pricing'],
            hierarchy={'home': {'type': 'page', 'path': '/'}}))
        self.assertEqual([r['fulfilled'] for r in result['pages_audit']], [True, False])
        self.assertFalse(result['all_pages_fulfilled'])
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]['type'], 'warning')
        self.assertEqual(issues[0]['category'], 'requirements')

    def test_no_requirements_still_skipped(self):
        result = self.engine._audit_requirements_fulfillment(types.SimpleNamespace(requirements=None), [])
        self.assertEqual(result, {'status': 'skipped', 'reason': 'no_requirements'})

    def test_empty_capability_set_has_no_new_capability_aggregate(self):
        result, issues = self.assert_unknown(self.artifact(capabilities=[]))
        self.assertEqual(result['capabilities_audit'], [])
        self.assertEqual(set(result), {'requested_pages_count', 'actual_pages_count', 'pages_audit',
                                       'capabilities_audit', 'all_pages_fulfilled'})
        self.assertTrue(result['all_pages_fulfilled'])  # Existing page-only behavior.
        self.assertEqual(issues, [])

    def test_existing_page_goal_regression_body_without_live_test_bootstrap(self):
        path = ADDON / 'tests/test_requirements_fulfillment.py'
        tree = ast.parse(path.read_text(encoding='utf-8'))
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'TestRequirementsFulfillment')
        method = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == 'test_05_validation_engine_audits_fulfillment')
        namespace = {'ArchitectureModel': models.ArchitectureModel, 'Content': models.Content,
                     'ValidationEngine': engine_module.ValidationEngine, 'MagicMock': Mock}
        exec(compile(ast.Module(body=[method], type_ignores=[]), str(path), 'exec'), namespace)
        self.artifact = models.WebsiteGenerationArtifact(requirements=models.RequirementModel(
            goals=['Home', 'Treatments', 'Dentists', 'Pricing', 'Contact'], capabilities=['bookings', 'leads', 'reviews']))
        namespace[method.name](self)

    def test_fixture_imports_no_live_application_or_guard(self):
        self.assertNotIn('odoo', sys.modules)
        self.assertNotIn('activation_guard', sys.modules)



    def browser_completion(self, artifact, path, identity_matches=True):
        # Execute the actual nested completion/skip/failure owners, not provider I/O.
        source = ast.parse((ADDON / 'services/generation/engines/validation_engine.py').read_text(encoding='utf-8'))
        cls = next(n for n in source.body if isinstance(n, ast.ClassDef) and n.name == 'ValidationEngine')
        method = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == '_execute_browser_validation')
        nodes = [n for n in method.body if isinstance(n, ast.FunctionDef) and n.name in ('_finish', '_skip', '_fail')]
        issues = [{'type': 'warning', 'category': 'SIMULATED', 'message': 'preserve diagnostic'}]
        prior = models.ValidationReport(issues=list(issues), build_acceptance={'ran': True, 'failed': False})
        evidence = {'ran': path != 'skip', 'failed': False, 'artifact_identity': diagnostics.artifact_identity(artifact)}
        self.engine._compute_final_acceptance = Mock(return_value={'accepted': path == 'success' and identity_matches})
        namespace = {**COMMON, **vars(models), **vars(base), '__package__': 'f12_offline',
            'self': self.engine, 'artifact': artifact, 'prior_report': prior, 'issues': issues,
            'evidence': evidence, 'identity_verified': identity_matches, 'expected_files': 'SIMULATED-files',
            'rendered_files_identity': lambda root: 'SIMULATED-files', 'renderer_id': 'react', 'renderer_identity_raw': 'react'}
        exec(compile(ast.Module(body=nodes, type_ignores=[]), 'actual_browser_completion', 'exec'), namespace)
        if path == 'skip':
            result = namespace['_skip']('SIMULATED-no-preview')
        elif path == 'failure':
            result = namespace['_fail']('SIMULATED-browser-failure')
        else:
            result = namespace['_finish'](True)
        return result, evidence, issues

    def test_browser_finish_success_failure_skip_replaces_complete_current_audit(self):
        stale = {'capabilities_audit': [{'capability': 'removed', 'fulfilled': True}]}
        artifact = self.artifact(capabilities=['leads'], goals=['Home'], metadata={
            'requirements_fulfillment': stale, 'capability_evidence': {'verified': True}})
        for path in ('success', 'failure', 'skip'):
            with self.subTest(trace='F12-SYNC-browser-' + path):
                result, evidence, issues = self.browser_completion(artifact, path)
                self.assertEqual(result.metadata['requirements_fulfillment'],
                                 self.engine._audit_requirements_fulfillment(artifact, []))
                self.assertEqual(result.metadata['requirements_fulfillment']['capabilities_audit'],
                                 [{'capability': 'leads', 'fulfilled': None}])
                self.assertEqual(result.artifact.validation.issues, issues)
                self.assertEqual(issues[0]['message'], 'preserve diagnostic')
                self.assertFalse(any(i.get('category') == 'requirements' for i in issues))
                self.assertEqual(result.success, path != 'failure')
                if path == 'failure': self.assertEqual(evidence['error'], 'SIMULATED-browser-failure')
                if path == 'skip': self.assertEqual(evidence['skip_reason'], 'SIMULATED-no-preview')
                self.assertIn('null', json.dumps(result.metadata['requirements_fulfillment']))
        self.assertIs(stale['capabilities_audit'][0]['fulfilled'], True)

    def test_browser_identity_mismatch_and_removed_capabilities_never_upgrade(self):
        for capabilities in (['leads'], []):
            artifact = self.artifact(capabilities=capabilities, metadata={
                'requirements_fulfillment': {'capabilities_audit': [{'capability': 'removed', 'fulfilled': True}]},
                'environment_id': 'UNBOUND', 'operation': {'ok': True}, 'simulated': True})
            result, evidence, _ = self.browser_completion(artifact, 'success', identity_matches=False)
            self.assertFalse(result.success)
            self.assertFalse(evidence['identity_verified'])
            self.assertEqual(result.metadata['requirements_fulfillment']['capabilities_audit'],
                             [{'capability': cap, 'fulfilled': None} for cap in capabilities])

    def test_supervisor_current_bounded_audit_ignores_stale_missing_and_forged_metadata(self):
        artifact = self.artifact(capabilities=['leads', 'x' * 400] + ['forms'] * 20,
            goals=['Home'] * 20, hierarchy={'home': {'type': 'page', 'path': '/'}})
        for metadata in ({}, {'requirements_fulfillment': None}, {'requirements_fulfillment': {
            'artifact_identity': diagnostics.artifact_identity(artifact),
            'capabilities_audit': [{'capability': 'removed', 'fulfilled': True}], 'raw': 'DO-NOT-COPY'}}):
            context = models.GenerationContext(context_id='SIMULATED-F12', artifact=artifact, metadata=metadata)
            projection = context.get_supervisor_evidence()['requirements_fulfillment']
            self.assertEqual(projection['artifact_identity'], diagnostics.artifact_identity(artifact))
            self.assertEqual(len(projection['capabilities_audit']), 12)
            self.assertEqual(len(projection['pages_audit']), 12)
            self.assertEqual(projection['requested_pages_count'], 20)
            self.assertTrue(projection['truncated'])
            self.assertEqual(projection['capabilities_audit'][0], {'capability': 'leads', 'fulfilled': None})
            self.assertEqual(len(projection['capabilities_audit'][1]['capability']), 80)
            self.assertNotIn('DO-NOT-COPY', json.dumps(projection))
            self.assertNotIn('removed', json.dumps(projection))
            self.assertTrue(all(row['fulfilled'] is None for row in projection['capabilities_audit']))
            projection['capabilities_audit'][0]['fulfilled'] = True
            self.assertIsNone(context.get_supervisor_evidence()['requirements_fulfillment']['capabilities_audit'][0]['fulfilled'])

    def test_supervisor_requirement_change_same_content_hash_refreshes_audit(self):
        old = self.artifact(capabilities=['leads'])
        new = old.evolve(requirements=models.RequirementModel(capabilities=['forms']))
        self.assertEqual(diagnostics.artifact_identity(old), diagnostics.artifact_identity(new))
        context = models.GenerationContext(context_id='SIMULATED-F12', artifact=new,
            metadata={'requirements_fulfillment': self.engine._audit_requirements_fulfillment(old, [])})
        audit = context.get_supervisor_evidence()['requirements_fulfillment']
        self.assertEqual(audit['capabilities_audit'], [{'capability': 'forms', 'fulfilled': None}])
        self.assertFalse(audit['truncated'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
