"""Actual correction owners with deterministic responses, never external inference."""
import sys,json,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import MagicMock,patch
sys.path.insert(0,'D:/ODOO/community/odoo')
from odoo.tools import config
import odoo.modules.module as modules
config.parse_config(['-c','D:/ODOO/configs/dev.conf']);modules.initialize_sys_path()
from odoo.addons.nexora_studio.services.generation.core.generation_context import *
from odoo.addons.nexora_studio.services.generation.core.generation_coordinator import GenerationCoordinator
from odoo.addons.nexora_studio.services.generation.core.runtime_interfaces import AIRuntimeAdapter
from odoo.addons.nexora_studio.services.generation.core.generation_state_manager import GenerationStateManager
from odoo.addons.nexora_studio.services.generation.core.review_diagnostics import artifact_identity,rendered_files_identity,structured_findings,deterministic_findings
from odoo.addons.nexora_studio.services.generation.engines.requirement_engine import RequirementEngine
from odoo.addons.nexora_studio.services.generation.engines.content_engine import ContentEngine
from odoo.addons.nexora_studio.services.generation.engines.code_generation_engine import CodeGenerationEngine
from odoo.addons.nexora_studio.services.generation.engines.validation_engine import ValidationEngine

FINDING={'requirement_code':'separate_demonstration_reviews','page':'/','section':'Testimonial','correction':'Keep two supplied labelled review entries.','observed_result':'mismatched'}
INSTRUCTION='Correct only / Testimonial: replace generic demonstration review copy with consultation-focused review copy; keep both labelled entries.'

def content(revision):
 return {'pages':{'/':{'seo':{'title':'Demonstration'},'metadata':{},'sections':[{'type':'Testimonial','semantic_heading':'Demonstration reviews','body':'Synthetic examples.',
  'items':[{'title':name,'body':('Consultation-focused synthetic review.' if revision>1 else 'Generic synthetic review.'),'badge':'Demonstration review'} for name in ('Demo A','Demo B')]}]}}}

class CorrectionEffectiveness(unittest.TestCase):
 def run_loop(self,decisions):
  with tempfile.TemporaryDirectory(dir='D:/ODOO/scratch',prefix='correction-test-') as tmp:
   assert Path(tmp).resolve().is_relative_to(Path('D:/ODOO/scratch').resolve())
   root=Path(tmp);(root/'src').mkdir();requests=[];evaluations=[];renders=[]
   pm=MagicMock();pm.env=NS(context={});calls={'content':0,'evaluate':0}
   def route(task_type,prompt,parameters):
    if task_type=='supervisor_prepare':return {'response':'{"is_valid":true}'}
    if task_type=='generate_content':
     calls['content']+=1;requests.append(json.loads(prompt.split('\n\nContext:\n')[1]))
     return {'response':json.dumps(content(calls['content']))}
    evaluations.append(json.loads(prompt));index=calls['evaluate'];calls['evaluate']+=1
    decision=decisions[min(index,len(decisions)-1)]
    if isinstance(decision,Exception):raise decision
    return {'response':json.dumps(decision)}
   pm.route_request.side_effect=route
   coord=object.__new__(GenerationCoordinator);coord.orchestrator=pm;coord.event_bus=MagicMock();coord.state_manager=GenerationStateManager()
   a=WebsiteGenerationArtifact(requirements=RequirementModel(raw_input='Two synthetic reviews in the Home review section.'),architecture=ArchitectureModel(component_hierarchy={'home':{'type':'page','path':'/','sections':['Testimonial']}}),workspace=Workspace(project_path=tmp))
   coord.state_manager.save_checkpoint(GenerationContext('test',artifact=a))
   coord._inject_planner_blueprint=lambda c,s:c
   runtime=NS(ai=AIRuntimeAdapter(pm))
   def pipeline(context,_runtime):
    artifact=RequirementEngine(None).execute(context.artifact,runtime).artifact
    artifact=ContentEngine(None).execute(artifact,runtime).artifact
    sections=artifact.content.pages['/']['sections'];section=sections[0]
    code,_=CodeGenerationEngine(None)._pattern_testimonial('Reviews',artifact,section['semantic_heading'],section['body'],None,{},['/'],0,sections)
    renders.append(code);(root/'src/Reviews.jsx').write_text(code)
    identity=artifact_identity(artifact)
    artifact=artifact.evolve(generation_metadata={**artifact.generation_metadata,'rendered_artifact_identity':identity,'rendered_files_identity':rendered_files_identity(tmp)},validation=ValidationReport(browser_validation={'ran':True,'artifact_identity':identity,'identity_verified':True,'routes':[]}))
    return context.evolve(artifact=artifact,state=GenerationState.COMPLETED)
   coord.pipeline=NS(run=pipeline)
   with patch('odoo.addons.nexora_studio.services.generation.core.generation_runtime.GenerationRuntime',return_value=runtime):
    result=coord.start_generation(a.requirements.raw_input,NS(id=99,workspace_id=NS(workspace_path=tmp),active_version_id=None),'test')
   self.last_checkpoint=coord.state_manager.load_checkpoint('test')
   return result,calls,requests,evaluations,renders

 def test_instruction_target_content_and_evidence_stay_together(self):
  result,calls,requests,evaluations,renders=self.run_loop([{'satisfies_requirements':False,'findings':[FINDING],'improvement_instruction':INSTRUCTION},{'satisfies_requirements':True,'findings':[]}])
  self.assertEqual(result.state,GenerationState.COMPLETED);self.assertEqual(calls,{'content':2,'evaluate':2})
  self.assertEqual(requests[1]['business']['supervisor_instruction'],INSTRUCTION)
  self.assertEqual(requests[1]['business']['targeted_corrections'][0]['page'],'/')
  self.assertEqual(requests[1]['business']['targeted_corrections'][0]['section'],'Testimonial')
  self.assertIn('Consultation-focused synthetic review.',renders[1]);self.assertNotIn('Generic synthetic review.',renders[1])
  self.assertEqual(renders[1].count('<Testimonial quote='),2);self.assertNotIn('Verified Patient',renders[1])
  self.assertEqual(evaluations[1]['artifact_identity'],artifact_identity(result.artifact))
  self.assertEqual(evaluations[1]['artifact_identity'],evaluations[1]['rendered_identity'])
  self.assertEqual(evaluations[1]['artifact_identity'],evaluations[1]['browser_identity'])
  self.assertNotEqual(evaluations[0]['artifact_identity'],evaluations[1]['artifact_identity'])

 def test_no_correction_after_third_evaluation(self):
  result,calls,*_=self.run_loop([{'satisfies_requirements':False,'findings':[FINDING],'improvement_instruction':INSTRUCTION}])
  self.assertEqual(calls,{'content':3,'evaluate':3});self.assertEqual(result.state,GenerationState.FAILED)
  self.assertEqual(result.metadata['supervisor_review']['reason'],'budget_exhausted')
  self.assertEqual(result.metadata['supervisor_review']['artifact_review_state'],'reviewed_rejected')
  self.assertEqual(result.metadata['supervisor_review']['artifact_identity'],artifact_identity(result.artifact))
  self.assertEqual(self.last_checkpoint.metadata['supervisor_review'],result.metadata['supervisor_review'])
  self.assertIs(self.last_checkpoint.metadata['supervisor_accepted'],False)

 def test_exception_leaves_current_artifact_unevaluated(self):
  result,calls,*_=self.run_loop([RuntimeError('private response body')])
  self.assertEqual(calls,{'content':1,'evaluate':1})
  self.assertEqual(result.metadata['supervisor_review']['artifact_review_state'],'unevaluated')
  self.assertEqual(self.last_checkpoint.metadata['supervisor_review']['artifact_review_state'],'unevaluated')
  self.assertNotIn('private response body',json.dumps(result.metadata))

 def test_diagnostics_cannot_retain_personal_data_or_secret_prose(self):
  findings=structured_findings([{**FINDING,'correction':'Email personal@example.invalid password=opaque-secret'}],['/'])
  self.assertNotIn('personal@',json.dumps(findings));self.assertNotIn('opaque-secret',json.dumps(findings))
  with self.assertRaises(ValueError):structured_findings([{**FINDING,'page':'https://secret.invalid'}],['/'])
  with self.assertRaises(ValueError):structured_findings([FINDING]*21,['/'])

 def test_stale_browser_identity_cannot_approve_changed_content(self):
  a=WebsiteGenerationArtifact(requirements=RequirementModel(raw_input='demonstration'),content=Content(pages=content(1)['pages']))
  identity=artifact_identity(a)
  a=a.evolve(content=Content(pages=content(2)['pages']),validation=ValidationReport(browser_validation={'ran':True,'artifact_identity':identity,'identity_verified':True}))
  self.assertFalse(ContentEngine.observable_requirements(a)['passed'])

 def browser_boundary(self,change_during_probe=False):
  with tempfile.TemporaryDirectory(dir='D:/ODOO/scratch',prefix='render-identity-test-') as tmp:
   root=Path(tmp);assert root.resolve().is_relative_to(Path('D:/ODOO/scratch').resolve())
   (root/'src').mkdir();entry=root/'src/App.jsx';entry.write_text('rendered artifact source')
   a=WebsiteGenerationArtifact(workspace=Workspace(project_path=tmp),design={'provider':'react'},
    content=Content(pages={'/':{'sections':[{'type':'Content','body':'Canonical content.'}]}}),
    validation=ValidationReport(build_acceptance={'ran':True,'failed':False,'build':{'success':True},'exit_code':0}))
   a=a.evolve(generation_metadata={'rendered_artifact_identity':artifact_identity(a),'rendered_files_identity':rendered_files_identity(tmp)})
   def probe(_request):
    if change_during_probe:entry.write_text('different source after browser started')
    return NS(success=True,error=None,data={'routes':[{'route':'/','success':True,'presentation':{'horizontal_overflow':False,'images':[]}}]})
   provider=NS(execute=probe)
   env={'nexora.preview_service':NS(check_health=lambda r:'healthy'),
    'nexora.runtime':NS(search=lambda *a,**k:NS(id=1)),
    'nexora.preview_runtime':NS(search=lambda *a,**k:NS(preview_url='http://127.0.0.1:3456',process_id=999,launcher_type='vite',allocated_port=3456)),
    'nexora.provider.playwright':provider}
   engine=ValidationEngine(None)
   with patch.object(engine,'_resolve_session',return_value=NS(id=99)):
    return engine._execute_browser_validation(a,NS(env=env))

 def test_native_validation_keeps_current_canonical_identity(self):
  result=self.browser_boundary()
  self.assertTrue(result.success,result.error)
  self.assertTrue(result.artifact.validation.browser_validation['identity_verified'])
  self.assertEqual(result.artifact.validation.browser_validation['artifact_identity'],artifact_identity(result.artifact))

 def test_native_validation_rejects_files_changed_during_probe(self):
  result=self.browser_boundary(change_during_probe=True)
  self.assertFalse(result.success)
  self.assertFalse(result.artifact.validation.browser_validation['identity_verified'])
  self.assertIn('rendered_artifact_matches_canonical',[i.get('code') for i in result.artifact.validation.issues])
  self.assertIn('rendered_artifact_matches_canonical',[f['requirement_code'] for f in deterministic_findings(result.artifact)])

if __name__=='__main__':unittest.main()
