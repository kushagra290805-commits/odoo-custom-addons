"""No-inference tests for isolation, durable consent and telemetry transport."""
import sys, unittest, json, os, tempfile
from types import SimpleNamespace as NS
from unittest.mock import MagicMock, patch
sys.path.insert(0,'D:/ODOO/community/odoo')
from odoo.tools import config
import odoo.modules.module as modules
config.parse_config(['-c','D:/ODOO/configs/dev.conf']);modules.initialize_sys_path()
from odoo.exceptions import ValidationError
from odoo.addons.nexora_studio.services.launchers.vite_launcher import ViteLauncher
from odoo.addons.nexora_studio.services.client_environment_service import ClientEnvironmentService
from odoo.addons.nexora_studio.services.ai.generic_openai_adapter import GenericOpenAIAdapter
from odoo.addons.nexora_studio.services.ai.provider_execution_policy import ProviderExecutionPolicy
from odoo.addons.nexora_studio.services.ai.telemetry_recorder import TelemetryRecorder
from odoo.addons.nexora_studio.services.generation.engines.code_generation_engine import CodeGenerationEngine
from odoo.addons.nexora_studio.services.generation.engines.content_engine import ContentEngine
from odoo.addons.nexora_studio.services.workspace_service import WorkspaceService

class Boundaries(unittest.TestCase):
 def binding(self,owner=989,project='Synthetic project'):
  project_record=MagicMock();project_record.__len__.return_value=1;project_record.id=989
  projects=MagicMock();projects.search.return_value=project_record
  service=MagicMock();service._get_project_lead_runtime_token.return_value='isolated-not-a-real-token'
  if owner!=989:service._get_project_lead_runtime_token.side_effect=ValidationError('Ownership mismatch')
  class Env(dict):lang='en_US'
  subject=NS(validate=lambda p:{'valid':True,'dependencies_checked':{'npm':'npm'}},env=Env({'nexora.project':projects,'nexora.client_environment_service':service}))
  runtime=NS(runtime_id=NS(builder_session_id=NS(id=17,project_id=NS(id=989) if project else False,project_name=project)))
  with tempfile.TemporaryDirectory(dir='D:/ODOO/scratch') as directory, patch.dict(os.environ,{'NEXORA_CLIENT_API_TOKEN':'isolated-not-a-real-token'}):
   result=ViteLauncher.prepare(subject,directory,3000,runtime)
  service.issue_client_api_token.assert_not_called()
  return result,projects

 def test_explicit_binding_uses_token_owner(self):
  result,_=self.binding();self.assertIn('NEXORA_CLIENT_API_TOKEN',result['env'])

 def test_cross_project_binding_rejected(self):
  with self.assertRaises(ValidationError):self.binding(owner=986)

 def test_unbound_discards_inherited_token_without_lookup(self):
  result,projects=self.binding(project='');self.assertNotIn('NEXORA_CLIENT_API_TOKEN',result['env']);projects.search.assert_not_called()

 def test_canonical_dom_id_and_boolean_literal(self):
  engine=CodeGenerationEngine(MagicMock())
  self.assertEqual(engine._section_module_issues('Fixture','function Fixture() { return <ContactForm requireConsent={true} /> }',known_identifiers={'ContactForm'}),[])

 def test_materialized_root_and_stored_workspace_path(self):
  from pathlib import Path
  with tempfile.TemporaryDirectory(dir='D:/ODOO/scratch') as directory:
   root=Path(directory);(root/'package.json').write_text('{}')
   subject=NS(_validate_and_get_root=lambda runtime:root,_get_workspace_root=lambda:Path('not-the-stored-root'))
   self.assertEqual(WorkspaceService.get_project_directory(subject,None),str(root))
   self.assertEqual(WorkspaceService.get_workspace_health(subject,NS(workspace_path=directory)),'valid')

 def test_review_aliases_preserve_supplied_entries(self):
  items=ContentEngine._normalize_section_items({'reviews':[{'author':'Demo A','quote':'Synthetic review A'},{'author':'Demo B','quote':'Synthetic review B'}]}, {})
  self.assertEqual([(i['title'],i['body']) for i in items],[('Demo A','Synthetic review A'),('Demo B','Synthetic review B')])

 def test_structured_reviews_render_individually_with_demo_disclosure(self):
  engine=CodeGenerationEngine(MagicMock())
  artifact=NS(requirements=NS(raw_input='Synthetic demonstration reviews',features=[]))
  with patch.object(engine,'_section_items',return_value=[{'title':'Demo A','body':'Synthetic review A'},{'title':'Demo B','body':'Synthetic review B'}]):
   code,_=engine._pattern_testimonial('ReviewsFixture',artifact,'Reviews','',None,[],[],0,[])
  self.assertEqual(code.count('<Testimonial '),2)
  self.assertIn('not real patient experiences',code)
  self.assertEqual(code.count('Demonstration review'),2)
  self.assertNotIn('rating=',code)

 def lead(self,consent):
  records=[];client_env=MagicMock();client_env.__getitem__.return_value.create.side_effect=lambda vals:(records.append(vals) or NS(id=42))
  cursor=MagicMock();cursor.__enter__.return_value=cursor
  service=NS(_client_api_prelude=lambda *a,**k:(NS(db_name='isolated_fixture',id=1),None),_client_module_installed=lambda *a:True,_client_error=lambda code:{'ok':False,'error_code':code},_client_registry_env=MagicMock(return_value=(None,cursor,lambda *a:client_env)))
  result=ClientEnvironmentService.client_api_create_lead(service,'isolated-not-a-real-token',{'name':'Synthetic fixture','message':'Synthetic enquiry','consent':consent})
  return result,records,service

 def test_consent_is_server_authored_and_durable_in_existing_record(self):
  result,records,_=self.lead(True);self.assertTrue(result['ok']);self.assertEqual(len(records),1)
  self.assertIn('Enquiry contact consent v1 acknowledged at ',records[0]['description'])
  self.assertIn('UTC. Text: I consent to being contacted about this enquiry.',records[0]['description'])

 def test_false_consent_never_creates_lead(self):
  result,records,service=self.lead(False);self.assertFalse(result['ok']);self.assertEqual(records,[]);service._client_registry_env.assert_not_called()

 def test_missing_consent_never_creates_lead(self):
  result,records,service=self.lead(None);self.assertFalse(result['ok']);self.assertEqual(records,[]);service._client_registry_env.assert_not_called()

 def telemetry(self,response_id):
  response={'choices':[{'message':{'content':'fixture response'}}],'model':'observed-model'}
  if response_id is not None:response['id']=response_id
  adapter=NS(resolve_provider_input=lambda **k:NS(base_url='http://not-called.invalid'),_http_post=lambda *a,**k:NS(raise_for_status=lambda:None,json=lambda:response))
  raw=GenericOpenAIAdapter.chat_completion(adapter,[{'role':'user','content':'fixture'}],model='requested-model')
  policy=NS(_is_circuit_open=lambda p:False,_record_success=lambda p:None)
  ctx=NS(provider='ai_credits',model='requested-model',retries=0,timeout=1,execution_id='simulated-unit-only',request_id='local-unit-request',job_id=0,project_id=0,builder_session_id=0,correlation_metadata={},capability='fixture',resolution_trace=None)
  normalized=ProviderExecutionPolicy.execute(policy,ctx,lambda timeout:raw)
  history=[]
  models={name:MagicMock() for name in ('nexora.ai_model_catalog','nexora.ai_execution_history','nexora.provider.metrics_aggregation','nexora.runtime_event')}
  for model in models.values():model.sudo.return_value=model
  models['nexora.ai_model_catalog'].search.return_value=None
  models['nexora.ai_execution_history'].create.side_effect=lambda vals:(history.append(vals) or NS(id=1))
  metric=NS(request_count=0,success_count=0,error_count=0,avg_latency_ms=0,total_tokens_consumed=0,write=lambda vals:None);metric.sudo=lambda:metric
  models['nexora.provider.metrics_aggregation'].search.return_value=metric
  env=MagicMock();env.__getitem__.side_effect=lambda name:models[name]
  with patch('odoo.fields.Date.context_today',return_value=__import__('datetime').date(2026,10,23)):
   TelemetryRecorder.record(NS(env=env),ctx,normalized,0.01)
  return normalized,json.loads(history[0]['resolution_trace'])

 def test_response_id_survives_adapter_policy_and_recorder(self):
  result,trace=self.telemetry('opaque-upstream-fixture-id');self.assertEqual(trace['provider_response_id'],'opaque-upstream-fixture-id');self.assertFalse(trace['is_confirmed']);self.assertEqual(trace['cost_source'],'untracked');self.assertFalse(trace['has_usage'])

 def test_absent_response_id_remains_null(self):
  result,trace=self.telemetry(None);self.assertIsNone(result['provider_response_id']);self.assertIsNone(trace['provider_response_id'])

if __name__=='__main__':unittest.main()
