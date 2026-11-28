"""No-inference regression coverage for observable acceptance and native registration."""
import sys,json,unittest
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import MagicMock,patch
sys.path.insert(0,'D:/ODOO/community/odoo')
from odoo.tools import config
import odoo.modules.module as modules
config.parse_config(['-c','D:/ODOO/configs/dev.conf']);modules.initialize_sys_path()
from odoo.addons.nexora_studio.services.generation.core.generation_context import WebsiteGenerationArtifact,RequirementModel,Content,ValidationReport
from odoo.addons.nexora_studio.services.generation.engines.content_engine import ContentEngine
from odoo.addons.nexora_studio.services.generation.engines.asset_engine import AssetEngine
from odoo.addons.nexora_studio.services.generation.engines.code_generation_engine import CodeGenerationEngine
from odoo.addons.nexora_studio.services.capability_providers_service import CapabilityProvidersService
sys.path.insert(0,'D:/ODOO/nexora-console/backend')
sys.path.append('C:/Users/kusha/AppData/Local/Programs/Python/Python311/Lib/site-packages')
from utils.runtime_events import review_result,event_observation
from adapters.execution_adapter import ExecutionAdapter

def artifact():
 return WebsiteGenerationArtifact(requirements=RequirementModel(raw_input='Synthetic dentist profiles and separate demonstration reviews.',business_category='Dental care',domain='agency'),content=Content(pages={
 '/doctors':{'sections':[{'type':'Content','semantic_heading':'Synthetic dentist profiles','items':[{'title':'Demo A','body':'Fictional profile A.','badge':'Synthetic profile'},{'title':'Demo B','body':'Fictional profile B.','badge':'Synthetic profile'}]}]},
 '/':{'sections':[{'type':'Testimonial','items':[{'title':'A','body':'Review A.','badge':'Demonstration review'},{'title':'B','body':'Review B.','badge':'Demonstration review'}]}]}}))

class ObservableAcceptance(unittest.TestCase):
 def test_individually_labelled_plural_entries_pass(self):self.assertTrue(ContentEngine.observable_requirements(artifact())['passed'])
 def test_missing_profiles_fail(self):
  a=artifact();a.content.pages['/doctors']['sections'][0]['items']=[];self.assertFalse(ContentEngine.observable_requirements(a)['passed'])
 def test_single_review_fails_plural_requirement(self):
  a=artifact();a.content.pages['/']['sections'][0]['items'].pop();self.assertFalse(ContentEngine.observable_requirements(a)['passed'])
 def test_unlabelled_profiles_fail(self):
  a=artifact()
  for i in a.content.pages['/doctors']['sections'][0]['items']:i['badge']='';i['body']='Care biography.'
  self.assertFalse(ContentEngine.observable_requirements(a)['passed'])
 def test_internal_instructions_fail_observable_check(self):
  a=artifact();a.content.pages['/']['sections'][0]['body']='Use the existing project-owned integration.'
  self.assertFalse(ContentEngine.observable_requirements(a)['passed'])
 def test_customer_normalization_preserves_real_paragraphs(self):
  self.assertEqual(ContentEngine._customer_text('Treatment\n\nDetails.'),'Treatment\n\nDetails.')
  self.assertEqual(ContentEngine._customer_text('Discuss care. Use the existing project-owned integration. Discuss fees.'),'Discuss care. Discuss fees.')
  self.assertEqual(ContentEngine._customer_text('Manage your sales pipeline.'),'Manage your sales pipeline.')
 def test_supervisor_gets_checks_not_just_prompt(self):
  from odoo.addons.nexora_studio.services.generation.core.generation_context import GenerationContext
  self.assertTrue(GenerationContext('fixture',artifact()).get_supervisor_evidence()['observable_requirements']['passed'])
 def test_zero_width_artwork_and_mobile_overflow_fail(self):
  a=artifact();a=replace(a,requirements=replace(a.requirements,mobile_expected=True))
  ev={'ran':True,'routes':[{'route':'/','presentation':{'horizontal_overflow':False,'images':[{'loaded':True,'width':0,'height':0}]}}],
      'mobile':{'presentation':{'horizontal_overflow':True,'images':[]}}}
  checks=ContentEngine.observable_requirements(a,browser_evidence=ev)
  self.assertFalse(checks['passed']);self.assertIn('mobile_no_horizontal_overflow',[c['code'] for c in checks['checks'] if not c['passed']])
 def test_service_pair_mismatch_fails_rendered_observation(self):
  a=artifact();a.content.pages['/']['sections'].append({'type':'ServicesGrid','items':[{'title':'Prevention','body':'Care A'}]})
  ev={'ran':True,'routes':[{'route':'/','presentation':{'horizontal_overflow':False,'images':[],'service_pairs':[{'title':'Prevention','body':'Care B'}]}}]}
  self.assertFalse(ContentEngine.observable_requirements(a,browser_evidence=ev)['passed'])
 def test_long_artwork_is_industry_specific_and_wrapped(self):
  svg=AssetEngine._build_hero_visual('Community dental care '+('long name '*10),'agency','Dental care')
  self.assertIn('DENTAL CARE',svg);self.assertNotIn('AGENCY',svg);self.assertGreater(svg.count('<text'),2)
 def test_profile_badge_survives_content_renderer(self):
  a=artifact();sections=a.content.pages['/doctors']['sections']
  code,_=CodeGenerationEngine(MagicMock())._pattern_content('Fixture',a,'Profiles','',None,{},['/'],0,sections)
  self.assertEqual(code.count('Synthetic profile'),2)
 def test_native_review_coverage_survives_technical_validation(self):
  from odoo.addons.nexora_studio.services.generation.engines.validation_engine import ValidationEngine
  from odoo.addons.nexora_studio.services.generation.core.generation_context import GenerationContext
  a=replace(artifact(),validation=ValidationReport(issues=[{'type':'warning','category':'review_coverage','code':'native_review_unavailable','reviewer':'mcp.page_reviewer'}]))
  runtime=NS(env={'nexora.design_orchestrator':NS(validate_design=lambda blueprint:{'issues':[],'scores':{}})})
  with patch.object(ValidationEngine,'_run_build_acceptance',return_value={'ran':False,'skipped':True,'failed':False}):
   result=ValidationEngine(MagicMock()).execute(a,runtime)
  self.assertIn('native_review_unavailable',[i.get('code') for i in result.artifact.validation.issues])
  self.assertEqual(GenerationContext('review',result.artifact).get_supervisor_evidence()['native_review_coverage'][0]['reviewer'],'mcp.page_reviewer')

class NativeRegistration(unittest.TestCase):
 def subject(self,impl='nexora.provider.playwright',existing=False):
  registry=MagicMock();registry.sudo.return_value=registry;registry.search.return_value=existing
  installer=MagicMock();provider={'capability_id':'mcp.playwright','capability_code':'playwright','display_name':'Browser check','category':'Browser Automation','provider':'microsoft','implementation_model':impl,'dependencies':['python:playwright']}
  env={'nexora.capability_registry':registry,'nexora.plugin_installer_service':installer,impl:MagicMock()}
  return NS(env=env,_get_native_providers=lambda:[provider]),installer
 def test_descriptor_contract_and_runtime_requirements(self):
  subject,installer=self.subject()
  with patch('importlib.util.find_spec',return_value=NS()):CapabilityProvidersService.register_all_providers(subject,namespace='mcp.playwright')
  desc=installer.install_descriptor.call_args.args[0]
  self.assertEqual(desc.capability_id,'mcp.playwright.1.0.0');self.assertEqual(desc.category,'tool');self.assertEqual(desc.dependencies,[])
  self.assertEqual(json.loads(installer.install_descriptor.return_value.write.call_args.args[0]['metadata_json'])['runtime_requirements'],['python:playwright'])
 def test_placeholder_never_registered(self):
  subject,installer=self.subject(impl='nexora.provider.placeholder');CapabilityProvidersService.register_all_providers(subject);installer.install_descriptor.assert_not_called()
 def test_existing_inactive_registration_never_enabled(self):
  subject,installer=self.subject(existing=NS(enabled=False));CapabilityProvidersService.register_all_providers(subject);installer.install_descriptor.assert_not_called()
 def test_missing_runtime_requirement_is_not_installed(self):
  subject,installer=self.subject()
  with patch('importlib.util.find_spec',return_value=None):CapabilityProvidersService.register_all_providers(subject)
  installer.install_descriptor.assert_not_called()

class Projection(unittest.TestCase):
 def test_unvalidated_acceptance_is_not_projected(self):
  self.assertIsNone(review_result(json.dumps({'review_result':{'decision':'accepted','reason':'accepted','contract_valid':False}})))
 def test_transport_drops_unrestricted_response_fields(self):
  review={'decision':'failed','reason':'invalid_contract','contract_valid':False,'attempt':1,'simulated':True,'response':'secret fixture'}
  message,metadata=event_observation({'runtime_type':'generation_review','message':json.dumps({'review_result':review})})
  self.assertIn('SIMULATED',message);self.assertNotIn('secret fixture',json.dumps(metadata))
 def test_http_success_without_review_is_application_error(self):
  client=MagicMock();client.is_connected.return_value=True;client.call.return_value={'status':'success'}
  with patch('adapters.execution_adapter.get_odoo_client',return_value=client):self.assertEqual(ExecutionAdapter().start_execution(1)['status'],'error')
 def test_explicit_validated_acceptance_is_projected(self):
  client=MagicMock();client.is_connected.return_value=True;client.call.return_value={'status':'success','review':{'decision':'accepted','contract_valid':True}}
  with patch('adapters.execution_adapter.get_odoo_client',return_value=client):self.assertEqual(ExecutionAdapter().start_execution(1)['status'],'success')

if __name__=='__main__':unittest.main()
