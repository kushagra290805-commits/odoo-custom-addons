"""Actual owners with mocked inference/runtime boundaries; no database or paid calls."""
import sys,json,unittest
from types import SimpleNamespace as NS
from unittest.mock import MagicMock,patch
sys.path.insert(0,'D:/ODOO/community/odoo')
from odoo.tools import config
import odoo.modules.module as modules
config.parse_config(['-c','D:/ODOO/configs/dev.conf']);modules.initialize_sys_path()
from odoo.addons.nexora_studio.services.generation.core.generation_coordinator import GenerationCoordinator
from odoo.addons.nexora_studio.services.generation.core.generation_context import GenerationContext,GenerationState,WebsiteGenerationArtifact,RequirementModel,Content
from odoo.addons.nexora_studio.services.generation.engines.code_generation_engine import CodeGenerationEngine
from odoo.addons.nexora_studio.services.builder_session_service import BuilderSessionService
from odoo.addons.nexora_studio.services.project_planner_service import ProjectPlannerService

class ReviewOutcomes(unittest.TestCase):
 def run_review(self,decision,mode='FULL',pipeline_state=GenerationState.COMPLETED,prepare=None):
  coord=object.__new__(GenerationCoordinator)
  ctx=GenerationContext('fixture',artifact=WebsiteGenerationArtifact(requirements=RequirementModel(raw_input='brief')))
  coord.state_manager=MagicMock();coord.state_manager.load_checkpoint.return_value=ctx
  coord.event_bus=MagicMock();coord.pipeline=MagicMock();coord.pipeline.run.return_value=ctx.evolve(state=pipeline_state)
  coord._inject_planner_blueprint=lambda context,session:context
  coord.orchestrator=MagicMock();coord.orchestrator.env=NS(context={})
  def route(task_type,prompt,parameters):
   if task_type=='supervisor_prepare':return {'response':json.dumps(prepare if prepare is not None else {'is_valid':True})}
   self.assertIn('satisfies_requirements',parameters['system_prompt'])
   if isinstance(decision,Exception):raise decision
   return {'response':json.dumps(decision)}
  coord.orchestrator.route_request.side_effect=route
  session=NS(id=99,workspace_id=NS(workspace_path='D:/fixture'),active_version_id=None)
  with patch('odoo.addons.nexora_studio.services.generation.core.generation_runtime.GenerationRuntime'):
   result=coord.start_generation('brief',session,'fixture',mode=mode)
  events=[type(call.args[0]).__name__ for call in coord.event_bus.publish.call_args_list]
  return result,coord,events

 def test_explicit_acceptance_completes(self):
  result,coord,events=self.run_review({'satisfies_requirements':True})
  self.assertEqual(result.state,GenerationState.COMPLETED);self.assertTrue(result.metadata['supervisor_accepted']);self.assertIn('GenerationCompleted',events);self.assertEqual(coord.pipeline.run.call_count,1)

 def test_observed_missing_instruction_is_failure(self):
  result,coord,events=self.run_review({'satisfies_requirements':False})
  self.assertEqual(result.state,GenerationState.FAILED);self.assertIn('no improvement instruction',result.metadata['pipeline_error']);self.assertNotIn('GenerationCompleted',events);self.assertIn('GenerationFailed',events);self.assertEqual(coord.pipeline.run.call_count,1)
  self.assertEqual(coord.state_manager.save_checkpoint.call_args.args[0].state,GenerationState.FAILED)

 def test_missing_or_nonboolean_decision_is_failure(self):
  for decision in ({'status':'approved'},{'satisfies_requirements':'false'},{'satisfies_requirements':1}):
   with self.subTest(decision=decision):
    result,_,events=self.run_review(decision);self.assertEqual(result.state,GenerationState.FAILED);self.assertNotIn('GenerationCompleted',events)

 def test_evaluation_exception_is_failure(self):
  result,_,events=self.run_review(RuntimeError('fixture unavailable'))
  self.assertEqual(result.state,GenerationState.FAILED);self.assertNotIn('GenerationCompleted',events)

 def test_evaluation_budget_stops_after_three_reviewed_executions(self):
  result,coord,events=self.run_review({'satisfies_requirements':False,'improvement_instruction':'fix the missing profiles','findings':[{'requirement_code':'individual_synthetic_profiles','page':'','section':'Content','correction':'Add labelled profiles.','observed_result':'missing'}]})
  self.assertEqual(coord.pipeline.run.call_count,3);self.assertEqual(result.state,GenerationState.FAILED);self.assertNotIn('GenerationCompleted',events)
  self.assertEqual(coord.orchestrator.route_request.call_count,4) # prepare + three evaluations, unchanged budget

 def test_manual_cap_still_requires_acceptance(self):
  result,coord,events=self.run_review({'satisfies_requirements':False,'improvement_instruction':'fix'},mode='MANUAL')
  self.assertEqual(coord.pipeline.run.call_count,1);self.assertEqual(result.state,GenerationState.FAILED);self.assertNotIn('GenerationCompleted',events)

 def test_mutation_does_not_call_supervisor(self):
  result,coord,events=self.run_review({},mode='MUTATION')
  self.assertEqual(result.state,GenerationState.COMPLETED);self.assertIsNone(result.metadata['supervisor_accepted']);coord.orchestrator.route_request.assert_not_called()
  self.assertNotIn('GenerationCompleted',events)

 def test_review_evidence_contains_brief_and_profiles(self):
  ctx=GenerationContext('evidence',artifact=WebsiteGenerationArtifact(requirements=RequirementModel(raw_input='Synthetic profiles required'),content=Content(pages={'/doctors':{'sections':[{'type':'Content','items':[{'title':'Demo A','body':'Fictional dentist','badge':'Synthetic'}]}]}})))
  evidence=ctx.get_supervisor_evidence();self.assertEqual(evidence['requirements']['brief'],'Synthetic profiles required');self.assertEqual(evidence['content']['/doctors'][0]['items'][0]['title'],'Demo A')

 def test_failed_native_validation_cannot_restore_completed_acceptance(self):
  result,coord,events=self.run_review({},pipeline_state=GenerationState.FAILED)
  self.assertEqual(result.state,GenerationState.FAILED);self.assertEqual(result.metadata['supervisor_review']['reason'],'pipeline_validation_failed')
  self.assertEqual(result.metadata['supervisor_review']['findings_source'],'deterministic_validation')
  coord.state_manager.rollback.assert_not_called();self.assertNotIn('GenerationCompleted',events)

 def test_invalid_prepare_is_a_durable_business_failure(self):
  result,coord,events=self.run_review({},prepare={'status':'opaque sensitive response'})
  self.assertEqual(result.state,GenerationState.FAILED);self.assertEqual(result.metadata['supervisor_review']['reason'],'prepare_rejected')
  self.assertNotIn('opaque',json.dumps(result.metadata));coord.pipeline.run.assert_not_called()

 def test_prepare_instruction_type_and_size_are_bounded(self):
  for instruction in (['unrestricted object'], 'x'*1501):
   result,coord,_=self.run_review({},prepare={'is_valid':True,'instruction':instruction})
   self.assertEqual(result.state,GenerationState.FAILED)
   self.assertEqual(result.metadata['supervisor_review']['artifact_review_state'],'unevaluated')
   coord.pipeline.run.assert_not_called()

 def test_correction_without_structured_target_fails_closed(self):
  result,coord,_=self.run_review({'satisfies_requirements':False,'improvement_instruction':'Fix unspecified content.'})
  self.assertEqual(result.metadata['supervisor_review']['reason'],'invalid_contract')
  self.assertEqual(result.metadata['supervisor_review']['artifact_review_state'],'unevaluated')
  self.assertEqual(coord.pipeline.run.call_count,1)

class GenerationPreflight(unittest.TestCase):
 def test_invalid_runtime_configuration_stops_generation_before_workspace(self):
  validator=MagicMock();validator.validate_configuration.side_effect=ValueError('Invalid version')
  subject=NS(env={'nexora.builder_configuration_service':validator},_lock_generation_session=MagicMock())
  with self.assertRaisesRegex(ValueError,'Invalid version'):
   BuilderSessionService.run_generation(subject,NS(builder_configuration_id=NS(id=1085)))
  subject._lock_generation_session.assert_not_called()

 def test_invalid_configuration_stops_planner_before_paid_work(self):
  session=MagicMock();session.exists.return_value=True;session.builder_configuration_id.id=1085
  sessions=MagicMock();sessions.browse.return_value=session
  validator=MagicMock();validator.validate_configuration.side_effect=ValueError('Invalid version')
  subject=NS(env={'nexora.builder_session':sessions,'nexora.builder_configuration_service':validator})
  result=ProjectPlannerService.start_planning(subject,1219,{})
  self.assertEqual(result,{'status':'error','error':'Invalid version'})

class RenderingContracts(unittest.TestCase):
 def test_service_descriptions_stay_with_their_titles(self):
  engine=CodeGenerationEngine(MagicMock());artifact=WebsiteGenerationArtifact()
  sections=[{'type':'ServicesGrid','items':[{'title':'Treatments','body':'Treatment details'},{'title':'Dentists','body':'Dentist details'}]}]
  for wrapper in (None,{'is_native':True,'main':'FeatureGrid'}):
   with self.subTest(wrapper=wrapper):
    code,_=engine._pattern_servicesgrid('Fixture',artifact,'Explore','Section introduction',wrapper,{},['/'],0,sections)
    self.assertIn('Section introduction',code)
    start=code.index('Treatments');end=code.index('Dentists');self.assertIn('Treatment details',code[start:end]);self.assertIn('Dentist details',code[end:])

 def test_faq_uses_contextual_subtitle(self):
  engine=CodeGenerationEngine(MagicMock())
  code,_=engine._pattern_faq('Fixture',WebsiteGenerationArtifact(),'Pricing questions','Discuss dental treatment fees.',None,[],['/'],0,[{'type':'FAQ','items':[{'question':'Fees?','answer':'Discuss at consultation.'}]}])
  self.assertIn("subtitle={'Discuss dental treatment fees.'}",code)

if __name__=='__main__':unittest.main()
