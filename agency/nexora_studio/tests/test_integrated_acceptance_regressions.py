"""Focused regressions from integrated acceptance 1226. No inference/network."""
import sys,json,unittest,tempfile
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import MagicMock,patch
sys.path.insert(0,'D:/ODOO/community/odoo')
from odoo.tools import config
import odoo.modules.module as modules
config.parse_config(['-c','D:/ODOO/configs/dev.conf']);modules.initialize_sys_path()
from odoo.addons.nexora_studio.services.builder_session_service import BuilderSessionService
from odoo.addons.nexora_studio.services.generation.core.generation_context import GenerationContext,GenerationState
from odoo.addons.nexora_studio.services.generation.core.generation_context import WebsiteGenerationArtifact,RequirementModel,Content
from odoo.addons.nexora_studio.services.generation.engines.content_engine import ContentEngine
from odoo.addons.nexora_studio.services.generation.engines.code_generation_engine import CodeGenerationEngine
from odoo.addons.nexora_studio.services.generation.engines.workspace_generator_engine import WorkspaceGeneratorEngine
from odoo.addons.nexora_studio.services.generation.core.workspace_adapter import WorkspaceAdapter
from odoo.addons.nexora_studio.services.generation.core.generation_context import TemplateResolution

class MutationVerdict(unittest.TestCase):
 def run_materialization(self,review,status='completed'):
  session=NS(id=1226,status=status,session_uuid='fixture',current_stage='DEPLOYMENT_READY')
  events=MagicMock();events.search.return_value=NS(message=json.dumps({'review_result':review}))
  subject=NS(env={'nexora.runtime_event':events,'nexora.ai_provider_manager':MagicMock()},
   _lock_generation_session=lambda s:s,_ensure_generation_workspace=MagicMock(),
   _resolve_session_requirements=lambda *a:'brief',_update_session_health_and_state=MagicMock(),_emit_event=MagicMock())
  transitions=[]
  def transition(s,state,reason):s.status=state;transitions.append((state,reason))
  subject.transition_state=transition
  ctx=GenerationContext('fixture',state=GenerationState.COMPLETED)
  with patch('odoo.addons.nexora_studio.services.generation.core.generation_coordinator.GenerationCoordinator') as coordinator:
   coordinator.return_value.start_generation.return_value=ctx
   self.assertTrue(BuilderSessionService.run_generation(subject,session,mode='MUTATION'))
  return session,subject
 def test_rejected_review_remains_failed_after_materialization(self):
  session,subject=self.run_materialization({'decision':'failed','reason':'budget_exhausted','contract_valid':True})
  self.assertEqual(session.status,'failed');self.assertEqual(session.current_stage,'Supervisor review failed')
  self.assertNotIn('generation.completed',[c.args[1] for c in subject._emit_event.call_args_list])
 def test_invalid_acceptance_does_not_become_completed(self):
  session,_=self.run_materialization({'decision':'accepted','contract_valid':False})
  self.assertEqual(session.status,'failed')
 def test_validated_accepted_review_retains_completed_lifecycle(self):
  session,_=self.run_materialization({'decision':'accepted','contract_valid':True})
  self.assertEqual(session.status,'completed')

class MissingReviewEvidence(unittest.TestCase):
 def subject(self):
  return WebsiteGenerationArtifact(requirements=RequirementModel(raw_input='Two synthetic reviews in the Home review section.'))
 def test_enrichment_cannot_invent_review_entries(self):
  page={'sections':[{'type':'Testimonial','body':'About this demonstration','items':[]}]}
  ContentEngine(MagicMock())._enrich_page_structured_items(page,[],self.subject())
  self.assertEqual(page['sections'][0]['items'],[])
 def test_missing_page_fallback_has_no_patient_claims(self):
  data=ContentEngine(MagicMock())._default_section_data('Testimonial','/','Home','Example','Dental care')
  self.assertEqual(data['items'],[]);self.assertEqual(data['body'],'')
 def test_section_copy_cannot_become_a_quote_or_rating(self):
  code,imports=CodeGenerationEngine(MagicMock())._pattern_testimonial('Reviews',self.subject(),'Reviews','Demonstration information',None,{},['/'],0,[{'type':'Testimonial','items':[]}])
  self.assertIn('return null',code);self.assertNotIn('Star',code);self.assertNotIn('quote=',code);self.assertFalse(imports)
 def test_home_requirement_is_checked_on_home(self):
  a=self.subject()
  items=[{'title':name,'body':'Fictional review','badge':'Demonstration review'} for name in ('A','B')]
  a=a.evolve(content=Content(pages={'/':{'sections':[{'type':'Testimonial','items':items}]},'/services':{'sections':[{'type':'Testimonial','items':[]}]}}))
  self.assertTrue(ContentEngine.observable_requirements(a)['passed'])
  a.content.pages['/']['sections'][0]['items']=[]
  a.content.pages['/services']['sections'][0]['items']=items
  self.assertFalse(ContentEngine.observable_requirements(a)['passed'])

class ScaffoldOwnership(unittest.TestCase):
 def test_template_refresh_cannot_replace_running_codegen_entry(self):
  with tempfile.TemporaryDirectory(dir='D:/ODOO/scratch',prefix='acceptance-regression-') as tmp:
   assert Path(tmp).resolve().is_relative_to(Path('D:/ODOO/scratch').resolve())
   root=Path(tmp);template=root/'template';workspace=root/'workspace'
   (template/'src').mkdir(parents=True);(template/'src/App.jsx').write_text('Welcome to {{project_name}}')
   (template/'package.json').write_text('{}')
   ws=WorkspaceAdapter(str(workspace));ws.write_file('src/App.jsx','export default function App(){return null;}')
   a=WebsiteGenerationArtifact(template=TemplateResolution(template_path=str(template),template_name='fixture'),
    design={'project_structure':{'src/App.jsx':'provider overwrite','src/components/Safe.jsx':'export default null;'}})
   result=WorkspaceGeneratorEngine(None).execute(a,NS(workspace=ws,metadata=NS(session_id='fixture')))
   self.assertTrue(result.success,result.error)
   self.assertEqual(ws.read_file('src/App.jsx'),'export default function App(){return null;}')
   self.assertTrue(ws.exists('package.json'))
   self.assertEqual(ws.read_file('src/components/Safe.jsx'),'export default null;')

if __name__=='__main__':unittest.main()
