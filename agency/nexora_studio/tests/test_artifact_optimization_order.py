"""F02 offline regressions: real owners, in-memory files, simulated boundaries.

No Odoo Registry, database, browser process, subprocess or external inference.
"""
import hashlib
import json
import sys
import unittest
from contextlib import ExitStack
from copy import deepcopy
from dataclasses import asdict, replace
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / 'community/odoo'))
from odoo.tools import config
import odoo.modules.module as modules
config.parse_config(['-c', str(ROOT / 'configs/dev.conf')])
modules.initialize_sys_path()

from odoo.addons.nexora_studio.services.generation.core.generation_context import (
    ArchitectureModel, Assets, ComponentTree, Content, GenerationContext,
    GenerationState, PreviewArtifacts, TemplateResolution, ValidationReport,
    WebsiteGenerationArtifact, Workspace,
)
from odoo.addons.nexora_studio.services.generation.core.generation_coordinator import GenerationCoordinator
from odoo.addons.nexora_studio.services.generation.core.generation_state_manager import GenerationStateManager
from odoo.addons.nexora_studio.services.generation.core.review_diagnostics import artifact_identity
from odoo.addons.nexora_studio.services.generation.engines.base_engine import EngineExecutionResult
from odoo.addons.nexora_studio.services.generation.engines.content_engine import ContentEngine
from odoo.addons.nexora_studio.services.generation.engines.optimization_engine import OptimizationEngine
from odoo.addons.nexora_studio.services.generation.engines.preview_engine import PreviewEngine
from odoo.addons.nexora_studio.services.generation.engines.validation_engine import ValidationEngine
from odoo.addons.nexora_studio.services.generation.pipeline.website_generation_pipeline import WebsiteGenerationPipeline

PACKAGE = 'odoo.addons.nexora_studio.services.generation.'


def synthetic_artifact():
    image = {'id':'synthetic', 'content':'<svg/>', 'metadata':{'labels':['Example']}}
    icon = {'id':'icon', 'metadata':{'variants':['simple']}}
    return WebsiteGenerationArtifact(
        architecture=ArchitectureModel(component_hierarchy={
            'home':{'type':'page','path':'/','sections':['Content']},
        }),
        component_tree=ComponentTree(
            nodes=[{'component_id':'content', 'code':'return null;', 'metadata':{'tags':['sample']}}],
            dependencies=['react','react-dom','unused-synthetic'],
            editor_props={'inst_synthetic':{'style':{'nested':['value']}}},
        ),
        content=Content(pages={'/':{
            'metadata':{'title':'Synthetic F02', 'optional':None, 'nested':{'tags':['keep']}},
            'seo':{'title':'Synthetic F02', 'description':'Offline fixture.'},
            'sections':[{'type':'Content','semantic_heading':'Example','body':'Synthetic canonical copy.'}],
        }}),
        assets=Assets(images=[image,deepcopy(image)], icons=[icon,deepcopy(icon)],
                      fonts=[{'family':'Inter','weights':[400,600]}]),
        template=TemplateResolution(template_path='/synthetic-template'),
        design={'provider':'react','project_structure':{
            'package.json':json.dumps({'dependencies':{'react':'18','react-dom':'18','react-router-dom':'6'}}),
            'src/main.jsx':'import App from "./App";',
            'index.html':'<html><head></head><body></body></html>',
        }},
    )


def stamped(artifact):
    identity = artifact_identity(artifact)
    return artifact.evolve(
        validation=ValidationReport(passed=True, build_acceptance={'ran':True},
            browser_validation={'ran':True,'artifact_identity':identity,'identity_verified':True},
            final_acceptance={'accepted':True}),
        previews=PreviewArtifacts(desktop_url='data:text/html,synthetic-old'),
        generation_metadata={'rendered_artifact_identity':identity,'rendered_files_identity':'old-files',
                             'unrelated':{'retain':['value']}},
    )


class MemoryWorkspace:
    root = Path('/synthetic-f02-memory')

    def __init__(self):
        self.files = {}
        self.operations = []

    def check_external_exists(self, _path):
        return True

    def import_external_directory(self, *_args, **_kwargs):
        self.operations.append('materialize')

    def exists(self, path):
        return path in self.files

    def read_file(self, path):
        return self.files[path]

    def write_file(self, path, value):
        self.files[path] = value

    def mkdir(self, _path):
        pass

    def identity(self, _root):
        manifest = sorted((p, hashlib.sha256(v.encode()).hexdigest())
                          for p,v in self.files.items() if p.startswith(('src/','public/')))
        return hashlib.sha256(json.dumps(manifest,separators=(',',':')).encode()).hexdigest()


class ArtifactOptimizationOrder(unittest.TestCase):
    def test_nested_inputs_detached_and_intentional_changes_retained(self):
        original = stamped(synthetic_artifact())
        snapshot = asdict(original)
        result = OptimizationEngine(None).execute(original, None)
        self.assertTrue(result.success)
        optimized = result.artifact
        self.assertEqual(asdict(original), snapshot)
        self.assertNotEqual(artifact_identity(optimized), artifact_identity(original))
        self.assertEqual(optimized.component_tree.dependencies, ['react','react-dom'])
        self.assertEqual(len(optimized.assets.images), 1)
        self.assertEqual(len(optimized.assets.icons), 1)
        self.assertNotIn('optional', optimized.content.pages['/']['metadata'])
        self.assertEqual(optimized.content.pages['/']['sections'], original.content.pages['/']['sections'])
        optimized.component_tree.nodes[0]['metadata']['tags'].append('changed')
        optimized.component_tree.editor_props['inst_synthetic']['style']['nested'].append('changed')
        optimized.assets.images[0]['metadata']['labels'].append('changed')
        optimized.assets.icons[0]['metadata']['variants'].append('changed')
        optimized.assets.fonts[0]['weights'].append(900)
        optimized.content.pages['/']['metadata']['nested']['tags'].append('changed')
        optimized.content.pages['/']['sections'][0]['body'] = 'changed'
        self.assertEqual(asdict(original), snapshot)

    def test_changed_output_invalidates_evidence_without_restamping(self):
        original = stamped(synthetic_artifact())
        execution = OptimizationEngine(None).execute(original, None)
        result = execution.artifact
        self.assertEqual(result.validation, ValidationReport())
        self.assertEqual(result.previews, PreviewArtifacts())
        self.assertNotIn('rendered_artifact_identity', result.generation_metadata)
        self.assertNotIn('rendered_files_identity', result.generation_metadata)
        self.assertEqual(result.generation_metadata['unrelated'], {'retain':['value']})
        for key in ('build_acceptance','browser_validation','final_acceptance','preview_runtime'):
            self.assertEqual(execution.metadata[key],{})
        self.assertTrue(original.validation.final_acceptance['accepted'])
        # If an old observation is supplied, the unchanged mismatch gate rejects it.
        checks = ContentEngine.observable_requirements(result, browser_evidence=original.validation.browser_validation)
        self.assertFalse(checks['passed'])
        self.assertIn('rendered_artifact_matches_canonical', [c['code'] for c in checks['checks'] if not c['passed']])

    def test_noop_preserves_identity_evidence_and_is_idempotent(self):
        once = OptimizationEngine(None).execute(synthetic_artifact(), None).artifact
        before = stamped(once)
        result = OptimizationEngine(None).execute(before, None).artifact
        self.assertEqual(asdict(result), asdict(before))
        self.assertEqual(artifact_identity(before), artifact_identity(result))
        self.assertTrue(ContentEngine.observable_requirements(result)['passed'])

    def test_later_real_change_still_fails_existing_gate(self):
        before = stamped(OptimizationEngine(None).execute(synthetic_artifact(), None).artifact)
        pages = deepcopy(before.content.pages)
        pages['/']['sections'][0]['body'] = 'Changed after browser observation.'
        after = before.evolve(content=Content(pages=pages))
        self.assertFalse(ContentEngine.observable_requirements(after)['passed'])
        self.assertEqual(after.validation.browser_validation['artifact_identity'], artifact_identity(before))

    def test_dependency_order_is_deterministic(self):
        a = synthetic_artifact()
        node = {**a.component_tree.nodes[0], 'code':'lucide-react framer-motion tailwind'}
        a = a.evolve(component_tree=replace(a.component_tree, nodes=[node]))
        result = OptimizationEngine(None).execute(a, None).artifact
        self.assertEqual(result.component_tree.dependencies,
                         ['framer-motion','lucide-react','react','react-dom','tailwindcss'])
        self.assertEqual(artifact_identity(result), artifact_identity(OptimizationEngine(None).execute(result, None).artifact))

    def test_mid_optimization_exception_cannot_mutate_input(self):
        original = synthetic_artifact()
        original = original.evolve(component_tree=replace(original.component_tree, nodes=[{'code':'invalid contract'}]))
        snapshot = asdict(original)
        with self.assertRaises(KeyError):
            OptimizationEngine(None).execute(original,None)
        self.assertEqual(snapshot,asdict(original))

    def exercise(self, mode='FULL', failure=False, strategy='none'):
        workspace = MemoryWorkspace()
        observations, events, requests = [], [], []
        manager = GenerationStateManager()
        bus = NS(publish=lambda event:events.append(event))
        orchestrator = MagicMock()
        orchestrator.env = NS(context={'nexora_review_simulated':True})
        def inference(task_type, prompt, parameters):
            requests.append(task_type)
            if task_type == 'supervisor_prepare':
                return {'response':'{"is_valid":true}'}
            if task_type == 'supervisor_evaluate':
                observations.append(('supervisor',json.loads(prompt)))
                return {'response':'{"satisfies_requirements":true,"findings":[]}'}
            raise AssertionError('Unexpected inference boundary: '+task_type)
        orchestrator.route_request.side_effect = inference
        def render_provider(operation, **kwargs):
            self.assertEqual(operation,'process_blueprint')
            observations.append(('renderer_inputs',deepcopy(kwargs)))
            files = deepcopy(synthetic_artifact().design['project_structure'])
            if kwargs['provider_name'] == 'react_three_fiber':
                from odoo.addons.nexora_studio.services.design.providers.react_three_fiber_provider import ReactThreeFiberProvider
                files['src/scene/Scene.jsx'] = ReactThreeFiberProvider()._generate_scene_jsx(NS(output_config=kwargs),{})
            return {'status':'success','provider':kwargs['provider_name'],'project_structure':files}
        env = {
            'nexora.design_orchestrator':NS(validate_design=lambda bp:{'issues':[]},execute_operation=render_provider),
            'nexora.preview_service':NS(check_health=lambda rec:'healthy'),
            'nexora.runtime':NS(search=lambda *a,**kw:NS(id=1)),
            'nexora.preview_runtime':NS(search=lambda *a,**kw:NS(
                preview_url='http://synthetic.invalid',process_id=1,launcher_type='vite',allocated_port=1)),
        }
        current = {'artifact':None}
        def before(engine, artifact):
            current['artifact'] = artifact
            observations.append((engine,artifact_identity(artifact)))
            if engine == 'DesignOrchestrationEngine':
                checkpoint = manager.load_checkpoint('f02-offline')
                for key in ('build_acceptance','browser_validation','final_acceptance','preview_runtime'):
                    self.assertEqual(checkpoint.metadata[key],{})
        runtime = NS(metadata=NS(session_id='-2'),workspace=workspace,env=env,
                     tools=NS(execute=lambda *a:[]),
                     hooks=NS(before_execute=before,after_execute=lambda *a:None,
                              before_state_transition=lambda *a:None,after_state_transition=lambda *a:None))
        runtime.get_scoped_view = lambda cls:runtime
        def probe(request):
            observations.append(('probe',artifact_identity(current['artifact'])))
            data = {'status':'passed','routes':[{
                'route':'/','success':True,'presentation':{'horizontal_overflow':False,'images':[]},
            }]}
            if current['artifact'].design.get('provider') == 'react_three_fiber':
                data['renderer_runtime'] = {'provider':'react_three_fiber','status':'healthy','initialized':True,
                    'canvas_present':True,'canvas_width':800,'canvas_height':600,'webgl_available':True}
            return NS(success=True,error=None,data=data)
        env['nexora.provider.playwright'] = NS(execute=probe)
        pipeline = WebsiteGenerationPipeline(orchestrator, manager, bus)
        # Earlier stages are outside F02. Only those boundaries are stubs;
        # optimizer, design bridge, workspace, codegen, review, validation and
        # preview are real; the rendering provider boundary is simulated.
        for state,(engine,_) in pipeline.registry.items():
            if state == GenerationState.CONTENT_GENERATED:
                break
            engine.execute = lambda artifact,runtime:EngineExecutionResult(True,artifact,{})
        if failure:
            pipeline.registry[GenerationState.CONTENT_GENERATED][0].execute = MagicMock(
                side_effect=ValueError('Synthetic optimization failure'))
        initial = synthetic_artifact()
        initial = initial.evolve(generation_metadata={'modular_blueprint':{'rendering':{'strategy':strategy}}})
        if strategy == 'webgl':
            first = {**initial.assets.images[0],'url':'/synthetic-first.glb'}
            second = {**first,'url':'/synthetic-discarded.glb'}
            initial = initial.evolve(assets=replace(initial.assets,images=[first,second]))
        if mode == 'MUTATION':
            # MUTATION's existing entry point is already-prepared canonical data.
            initial = OptimizationEngine(None).execute(initial,None).artifact.evolve(
                workspace=Workspace(session_id='-2',project_path=str(workspace.root),is_ready=True))
        start = GenerationState.WORKSPACE_PREPARED if mode == 'MUTATION' else GenerationState.PENDING
        prior_metadata = {key:{'old_observation':True} for key in (
            'build_acceptance','browser_validation','final_acceptance','preview_runtime')}
        manager.save_checkpoint(GenerationContext('f02-offline',artifact=initial,state=start,metadata=prior_metadata))
        coordinator = object.__new__(GenerationCoordinator)
        coordinator.orchestrator, coordinator.pipeline = orchestrator,pipeline
        coordinator.state_manager, coordinator.event_bus = manager,bus
        coordinator._inject_planner_blueprint = lambda context,session:context
        session = NS(id=-2,workspace_id=NS(workspace_path=str(workspace.root)),active_version_id=None)
        def build(_engine, artifact, runtime, issues):
            observations.append(('build',artifact_identity(artifact)))
            return {'ran':True,'failed':False,'build':{'success':True},'exit_code':0}
        with ExitStack() as stack:
            # No actual filesystem identity, build, preview launch or browser.
            stack.enter_context(patch(PACKAGE+'core.generation_runtime.GenerationRuntime',return_value=runtime))
            stack.enter_context(patch(PACKAGE+'core.review_diagnostics.rendered_files_identity',workspace.identity))
            stack.enter_context(patch.object(ValidationEngine,'_run_build_acceptance',build))
            stack.enter_context(patch.object(ValidationEngine,'_resolve_session',return_value=session))
            stack.enter_context(patch.object(PreviewEngine,'_run_preview_runtime',return_value={'ran':True,'failed':False}))
            stack.enter_context(patch(PACKAGE+'engines.validation_engine.os.path.isdir',return_value=True))
            if failure:
                with self.assertRaisesRegex(ValueError,'Synthetic optimization failure'):
                    coordinator.start_generation('',session,'f02-offline',mode=mode)
                result = None
            else:
                result = coordinator.start_generation('',session,'f02-offline',mode=mode)
        return result, observations, workspace, events, requests, manager

    def test_real_pipeline_optimizes_before_materialize_build_probe_and_supervisor(self):
        result,observations,workspace,events,requests,manager = self.exercise()
        self.assertEqual(result.state,GenerationState.COMPLETED)
        self.assertIs(result.metadata['supervisor_accepted'],True)  # SIMULATED only
        names = [row[0] for row in observations]
        self.assertLess(names.index('OptimizationEngine'),names.index('DesignOrchestrationEngine'))
        self.assertLess(names.index('DesignOrchestrationEngine'),names.index('WorkspaceGeneratorEngine'))
        self.assertLess(names.index('WorkspaceGeneratorEngine'),names.index('CodeGenerationEngine'))
        self.assertLess(names.index('CodeGenerationEngine'),names.index('build'))
        self.assertLess(names.index('build'),names.index('PreviewEngine'))
        self.assertLess(names.index('PreviewEngine'),names.index('probe'))
        self.assertLess(names.index('probe'),names.index('supervisor'))
        identity = artifact_identity(result.artifact)
        evidence = next(value for name,value in observations if name == 'supervisor')
        self.assertEqual(evidence['artifact_identity'],identity)
        self.assertEqual(evidence['rendered_identity'],identity)
        self.assertEqual(evidence['browser_identity'],identity)
        self.assertEqual(next(value for name,value in observations if name == 'probe'),identity)
        self.assertTrue(result.artifact.validation.browser_validation['identity_verified'])
        self.assertTrue(result.artifact.validation.final_acceptance['accepted'])
        self.assertEqual(result.artifact.component_tree.dependencies,['react','react-dom'])
        renderer_inputs = next(value for name,value in observations if name == 'renderer_inputs')
        self.assertEqual(len(renderer_inputs['renderer_assets']),3)  # image + icon + font, deduplicated
        self.assertEqual(renderer_inputs['renderer_assets'][0],result.artifact.assets.images[0])
        snapshot = json.loads(workspace.files['.nexora/workspace_meta.json'])
        self.assertNotIn('optional',snapshot['content']['pages']['/']['metadata'])
        self.assertEqual(len(snapshot['assets']['images']),1)
        self.assertIn('Synthetic canonical copy.',workspace.files['src/pages/index.tsx'])
        self.assertEqual(requests,['supervisor_prepare','supervisor_evaluate'])
        transitions = [e for e in events if e.event_type == 'StateTransitionCompleted']
        self.assertEqual(len(transitions),20)
        self.assertEqual(transitions[-1].current_state,'DEPLOYMENT_READY')
        self.assertTrue(all(e.metadata['total_steps'] == 20 for e in transitions))
        self.assertEqual(manager.load_checkpoint('f02-offline').artifact,result.artifact)

    def test_manual_retains_missing_approval_and_no_added_evaluation(self):
        result,observations,workspace,events,requests,_ = self.exercise(mode='MANUAL')
        self.assertEqual(result.state,GenerationState.FAILED)
        self.assertIs(result.metadata['supervisor_accepted'],False)
        self.assertEqual(result.metadata['supervisor_review']['artifact_review_state'],'unevaluated')
        self.assertEqual(requests,['supervisor_prepare'])
        self.assertEqual(sum(name == 'probe' for name,_ in observations),1)

    def test_r3f_scene_synthesis_uses_optimized_asset_selection(self):
        result,observations,workspace,events,requests,_ = self.exercise(strategy='webgl')
        self.assertEqual(result.state,GenerationState.COMPLETED)
        scene = workspace.files['src/scene/Scene.jsx']
        self.assertIn("useGLTF('/synthetic-first.glb')",scene)
        self.assertNotIn('synthetic-discarded',scene)
        self.assertEqual(result.artifact.design['provider'],'react_three_fiber')
        self.assertEqual(result.artifact.validation.browser_validation['artifact_identity'],artifact_identity(result.artifact))
        self.assertEqual(requests,['supervisor_prepare','supervisor_evaluate'])

    def test_mutation_rematerializes_without_optimization_or_inference_after_probe(self):
        result,observations,workspace,events,requests,_ = self.exercise(mode='MUTATION')
        self.assertEqual(result.state,GenerationState.COMPLETED)
        self.assertIsNone(result.metadata['supervisor_accepted'])
        self.assertEqual(requests,[])
        self.assertNotIn('OptimizationEngine',[name for name,_ in observations])
        self.assertEqual(sum(name == 'probe' for name,_ in observations),1)
        self.assertEqual(result.artifact.validation.browser_validation['artifact_identity'],artifact_identity(result.artifact))

    def test_optimizer_failure_stops_before_materialization_and_review(self):
        result,observations,workspace,events,requests,_ = self.exercise(failure=True)
        self.assertIsNone(result)
        self.assertEqual(workspace.files,{})
        self.assertEqual(requests,['supervisor_prepare'])
        self.assertEqual(sum(e.event_type == 'EngineFailed' and e.engine_name == 'OptimizationEngine' for e in events),2)
        self.assertNotIn('GenerationCompleted',[e.event_type for e in events])
        self.assertIn('GenerationFailed',[e.event_type for e in events])
        self.assertNotIn('probe',[name for name,_ in observations])

    def test_legacy_browser_checkpoint_never_optimizes_checked_artifact(self):
        artifact = stamped(synthetic_artifact())
        context = GenerationContext('legacy-f02',artifact=artifact,state=GenerationState.BROWSER_VALIDATED)
        pipeline = WebsiteGenerationPipeline(None,GenerationStateManager())
        with patch.object(OptimizationEngine,'execute',side_effect=AssertionError('Late optimizer')):
            result = pipeline.run(context)
        self.assertEqual(result.state,GenerationState.COMPLETED)
        self.assertEqual(result.artifact,artifact)
        self.assertEqual(result.artifact.validation.browser_validation['artifact_identity'],artifact_identity(result.artifact))


if __name__ == '__main__':
    unittest.main()
