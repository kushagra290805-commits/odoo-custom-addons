# F02 fresh-generation offline harness. Run with python -I -S -B.
# Reuses guarded AST loader from accepted receipt exec-a6d4f657-d1b7-4951-b2ef-7822665ddc42.
# Application package initialization and test-module bootstrap are never executed.
import base64, uuid
import ast, builtins, copy, dataclasses, enum, hashlib, json, logging, os, pathlib, re, socket, subprocess, sys, threading, time, traceback, types
from abc import ABC, abstractmethod
from contextlib import ExitStack
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple, Set, Type, Union
from unittest.mock import patch
from collections.abc import Mapping

ADDON=pathlib.Path('D:/ODOO/custom-addons/agency/nexora_studio')
expected={
'services/generation/core/generation_context.py':'c4c78bf2fefadb88556dada4912d2addac951ffc8f2ccea4522c34d63963eec9',
'services/generation/core/generation_coordinator.py':'4a349f02ad6e011c63de2429ce65d3619e5818cc742ea27dcd7b08b8d25cc616',
'services/generation/core/review_diagnostics.py':'0398625ad66b52bdf0607314bf95577430aaa331ca0220b74ad5f3512c8c103e',
'services/generation/engines/validation_engine.py':'3c12ddfcec75c85ea52463e57d1419d3a858081051ad6135bd4a319216528be3',
'services/generation/engines/content_engine.py':'ac04edaab9fe985486627d655cfd1b3e7a9bfc5030e0fa6668fad8c8be1d5a0e',
'services/generation/engines/base_engine.py':'9e82957b4b073e9d3b4e0a784f0706428c8dbc71b54731ca9e4b932e3da274a6',
'services/generation/pipeline/website_generation_pipeline.py':'86e82ee990780bc0e879a61270de9a6e428937f6c9dbe0b980bf924c885b36ed',
'services/generation/events/events.py':'0e70f4076f127c1a8073d1fe9acec418d4800a8e79852e32965669e951e27080',
'services/generation/events/pipeline_event_bus.py':'5ed9acf048648422748f0e4328ddda812d943a600b6a17ec35d1efb189fea115',
'services/generation/stages/json_utils.py':'16ba7a21baa493eb6302bde3953d996906ae7ba4bdc48e6d85808466d2f3cd0e',
'tests/test_capability_audit_unknown.py':'d1fa7d2273dc186c467f52036f77d24272b75b19cb360c8e8222ce12542cf18f',
}
expected.update({"services/generation/engines/optimization_engine.py":"590cf797cb0b09f4452c9d2daec53d2660135f0a17f15d905692757f07a6bd4f","services/generation/engines/design_orchestration_engine.py":"49c192d324a1c7c543cb960f62f5aed9fdf34671bdf5d2fbafa503c873ea9897","services/generation/engines/workspace_generator_engine.py":"6685b28e9878f7da86fd70ee5ba8df396b9452167856beb89c9a64285e47ee73","services/generation/engines/code_generation_engine.py":"41a4d6cc9b6461285c639a4606abde079ed0716e2acc568244e1f793eafc5182","services/generation/engines/review_engine.py":"36abbdd373848030ae51ecc558b39e0c32ae333d2ec7f1fb58b185d473aef5d1","services/generation/engines/preview_engine.py":"747b2168256724442e10d744014f61bd697375a61839c76ac2da67cf46e6241f","services/generation/engines/component_intelligence_engine.py":"59c242c7905b41f5e8eeea94e74eb7ce198587158c93732355a68196eced4a15","services/generation/core/editor_schema.py":"bf2fddfd3f834a4a8fb1deffd427733171cc912971180132acfd2299b852af86","services/design/design_blueprint.py":"e04310ed318a80f3357da90867768429182aeb19cef35429cc7784deb2d903a4","services/design/providers/rendering_provider.py":"32e5b453eda910972c616a702e2e158d9c527b26408652adde5dee18d043d5e0","services/design/providers/provider_registry.py":"91181f3fcef647a6d79776550483c8e89ca4792e5f93d659057bf9b7114b1026","tests/test_artifact_optimization_order.py":"f20a21e2895ac83010e9ef269b6be9be9f01b1440ed08385c97434bb4661d338"})
normalize=lambda p:os.path.normcase(os.path.abspath(os.fspath(p)))
allowed={normalize(ADDON/p) for p in expected}
violations=[]; reads=set()
def deny(label):
 violations.append(label)
 raise AssertionError('Forbidden isolated boundary: '+label)
def blocked(*a,**k): return deny('external-operation')
def audit(event,args):
 if event=='open':
  path,mode,flags=args
  if not isinstance(path,(str,bytes,os.PathLike)): return deny('file-descriptor-access')
  key=normalize(path)
  if key not in allowed or flags & (os.O_WRONLY|os.O_RDWR|os.O_CREAT|os.O_TRUNC|os.O_APPEND): return deny('file-access')
  reads.add(key)
 if event.startswith(('socket.','subprocess.','sqlite3.','ctypes.')) or event in ('os.system','os.exec','os.posix_spawn','os.spawn','os.fork','os.kill','os.mkdir','os.remove','os.rename','os.rmdir','os.chmod','os.truncate','os.putenv','os.unsetenv','os.listdir','os.scandir','os.startfile'):
  return deny(event)
class NoEnvironment(Mapping):
 def __getitem__(self,key): return deny('environment-read')
 def __iter__(self): return deny('environment-iteration')
 def __len__(self): return deny('environment-length')
original_import=builtins.__import__; preloaded=set(sys.modules)
def guarded_import(name,globals=None,locals=None,fromlist=(),level=0):
 if level or name.startswith(('odoo','activation_guard')): return deny('application-import')
 if name not in preloaded and not name.startswith('f12_offline'): return deny('unreviewed-import:'+name)
 return original_import(name,globals,locals,fromlist,level)
guards=ExitStack()
for obj,name in [(subprocess,'Popen'),(subprocess,'run'),(subprocess,'call'),(socket,'socket'),(socket,'create_connection'),(socket,'getaddrinfo'),(threading.Thread,'start'),(os,'system'),(os,'execve'),(os,'kill'),(os,'getenv')]:
 guards.enter_context(patch.object(obj,name,blocked))
guards.enter_context(patch.object(os,'environ',NoEnvironment()))
guards.enter_context(patch.object(builtins,'__import__',guarded_import))
sys.addaudithook(audit)
assert sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode
sha=lambda b:hashlib.sha256(b).hexdigest()
before={p:(ADDON/p).read_bytes() for p in expected}
assert {p:sha(b) for p,b in before.items()}==expected, 'Source drift: stop'
logger=logging.getLogger('OFFLINE-F02-INTEGRATION');logger.handlers=[logging.NullHandler()];logger.propagate=False
COMMON=dict(dataclass=dataclasses.dataclass,field=dataclasses.field,replace=dataclasses.replace,Enum=enum.Enum,
 Any=Any,Dict=Dict,List=List,Optional=Optional,Tuple=Tuple,time=time,datetime=datetime,timezone=timezone,
 Set=Set,Type=Type,Union=Union,asdict=dataclasses.asdict,deepcopy=copy.deepcopy,Path=pathlib.Path,
 json=json,re=re,hashlib=hashlib,base64=base64,uuid=uuid,
 ABC=ABC,abstractmethod=abstractmethod,traceback=traceback,_logger=logger)
package=types.ModuleType('f12_offline');package.__path__=[];sys.modules[package.__name__]=package
# Reuse the established definition loader, extending only its explicit import aliases.
helper_tree=ast.parse(before['tests/test_capability_audit_unknown.py'])
loader=next(n for n in helper_tree.body if isinstance(n,ast.FunctionDef) and n.name=='definitions')
loader_original_sha=sha(ast.dump(loader,include_attributes=False).encode())
aliases_node=next(n for n in loader.body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='aliases' for t in n.targets))
extra_aliases={
 'core.review_diagnostics':'f12_offline.review_diagnostics',
 'odoo.addons.nexora_studio.services.design.providers.provider_registry':'f12_offline.provider_registry',
 'odoo.addons.nexora_studio.services.generation.engines.review_engine':'f12_offline.review',
 'odoo.addons.nexora_studio.services.generation.engines.component_intelligence_engine':'f12_offline.component_tokens',
 'odoo.addons.nexora_studio.services.providers.asset':'f12_offline.asset_boundary',
 'content_engine':'f12_offline.content_engine',
 'odoo.addons.nexora_studio.services.generation.events.events':'f12_offline.events',
 'odoo.addons.nexora_studio.services.generation.core.generation_context':'f12_offline.models',
 'odoo.addons.nexora_studio.services.generation.core.generation_runtime':'f12_offline.runtime',
 'odoo.addons.nexora_studio.services.generation.stages.json_utils':'f12_offline.json_utils',
 'odoo.addons.nexora_studio.services.providers.execution_models':'f12_offline.execution_models',
}
for key,value in extra_aliases.items():
 aliases_node.value.keys.append(ast.Constant(key));aliases_node.value.values.append(ast.Constant(value))
ast.fix_missing_locations(loader)
exec(compile(ast.Module(body=[loader],type_ignores=[]),'<existing-definition-loader-with-explicit-import-aliases>','exec'),globals())
diag_tree=ast.parse(before['services/generation/core/review_diagnostics.py'])
constants={n.targets[0].id:ast.literal_eval(n.value) for n in diag_tree.body if isinstance(n,ast.Assign) and len(n.targets)==1 and isinstance(n.targets[0],ast.Name) and n.targets[0].id in ('ACTIONS','SECTIONS','RESULTS')}
diagnostics=definitions('services/generation/core/review_diagnostics.py','review_diagnostics',
 {'hashlib':hashlib,'json':json,'asdict':dataclasses.asdict,'re':re,**constants},
 {'artifact_identity','structured_findings','deterministic_findings'})
file_observations=[]
def fake_rendered_files_identity(root):
 assert root=='SIMULATED-workspace'
 file_observations.append(root)
 return 'SIMULATED-files'
diagnostics.rendered_files_identity=fake_rendered_files_identity
models=definitions('services/generation/core/generation_context.py','models')
events=definitions('services/generation/events/events.py','events')
base=definitions('services/generation/engines/base_engine.py','base',vars(models),{'EngineExecutionResult','BaseGenerationEngine'})
content=definitions('services/generation/engines/content_engine.py','content_engine',
 {**vars(models),**vars(base),'re':re,'json':json},{'ContentEngine'})
fake_os=types.SimpleNamespace(path=types.SimpleNamespace(isdir=lambda p:str(p)==str(fixture.MemoryWorkspace.root),join=os.path.join))
validation=definitions('services/generation/engines/validation_engine.py','validation',
 {**vars(models),**vars(base),'os':fake_os,'_BROWSER_ISSUE_CAP':10},{'ValidationEngine'})
bus_module=definitions('services/generation/events/pipeline_event_bus.py','bus',
 {**vars(events),'PipelineEventSubscriber':object},{'PipelineEventBus'})
pipeline_module=definitions('services/generation/pipeline/website_generation_pipeline.py','pipeline',
 {**vars(models),**vars(events),'PipelineEventBus':bus_module.PipelineEventBus},{'_bounded_event_metadata','WebsiteGenerationPipeline'})
parser=definitions('services/generation/stages/json_utils.py','json_utils',
 {'json':json,'re':re},{'_strip_code_fences','_is_likely_truncated','extract_and_parse_json_object'})
coordinator_module=definitions('services/generation/core/generation_coordinator.py','coordinator',
 vars(models),{'GenerationCoordinator'})
runtime_module=types.ModuleType('f12_offline.runtime');sys.modules[runtime_module.__name__]=runtime_module
request_module=types.ModuleType('f12_offline.execution_models');sys.modules[request_module.__name__]=request_module
request_module.ProviderExecutionRequest=types.SimpleNamespace

# Load only reviewed constant expressions, never imports or module bootstrap.
def constants_for(relative):
 values = dict(COMMON)
 for node in ast.parse(before[relative]).body:
  if not isinstance(node, (ast.Assign, ast.AnnAssign)):
   continue
  target = node.targets[0] if isinstance(node, ast.Assign) else node.target
  if not isinstance(target, ast.Name) or target.id == '_logger':
   continue
  for child in ast.walk(node.value):
   if isinstance(child, ast.Call):
    assert isinstance(child.func, ast.Attribute) and isinstance(child.func.value, ast.Name)
    assert (child.func.value.id, child.func.attr) == ('re', 'compile')
  values[target.id] = eval(compile(ast.Expression(node.value), '<reviewed-constant>', 'eval'), values)
 return {k:v for k,v in values.items() if k not in COMMON}

def actual(relative, name, namespace=None, selected=None):
 return definitions(relative, name, {**constants_for(relative), **(namespace or {})}, selected)

fixture = definitions('tests/test_artifact_optimization_order.py', 'fixture', vars(models),
                 {'synthetic_artifact', 'MemoryWorkspace'})
provider_types = actual('services/design/providers/rendering_provider.py', 'provider_types')
provider_registry = actual('services/design/providers/provider_registry.py', 'provider_registry', vars(provider_types))
blueprint = actual('services/design/design_blueprint.py', 'blueprint')
validation.DesignBlueprint = blueprint.DesignBlueprint
editor = actual('services/generation/core/editor_schema.py', 'editor')
component_tokens = actual('services/generation/engines/component_intelligence_engine.py',
                          'component_tokens', selected={'_tokens', '_expanded_tokens'})
asset_boundary = types.ModuleType('f12_offline.asset_boundary')
asset_boundary.pexels_provider = types.SimpleNamespace(download_photo=blocked)
sys.modules[asset_boundary.__name__] = asset_boundary
engine_ns = {**vars(models), **vars(base), 'os':fake_os}
optimization = actual('services/generation/engines/optimization_engine.py', 'optimization',
                       {**engine_ns, 'artifact_identity':diagnostics.artifact_identity})
design = actual('services/generation/engines/design_orchestration_engine.py', 'design', engine_ns)
workspace_engine = actual('services/generation/engines/workspace_generator_engine.py', 'workspace', engine_ns)
review = actual('services/generation/engines/review_engine.py', 'review', engine_ns)
codegen = actual('services/generation/engines/code_generation_engine.py', 'codegen', {**engine_ns, **vars(editor)})
preview_engine = actual('services/generation/engines/preview_engine.py', 'preview', engine_ns)

# Actual pipeline constructor/registry. Earlier generation stages are outside F02.
# Their synthetic output is the retained fixture; their execute method is explicitly fake.
class EarlierStage:
 def __init__(self, orchestrator): pass
 def execute(self, artifact, runtime):
  return base.EngineExecutionResult(True, artifact, {})

for name in ('RequirementEngine','BusinessResearchEngine','KnowledgeEnrichmentEngine',
             'PlanningEngine','ArchitectureEngine','ComponentDiscoveryEngine','ComponentRankingEngine',
             'ComponentIntelligenceEngine','ThemeEngine','TemplateResolutionEngine','AssetEngine','ContentEngine'):
 pipeline_module.__dict__[name] = type('Fake'+name, (EarlierStage,), {})
for module in (optimization, design, workspace_engine, codegen, review, validation, preview_engine):
 for name, value in vars(module).items():
  if isinstance(value, type) and value.__module__ == module.__name__:
   pipeline_module.__dict__[name] = value

class InMemoryState:
 def __init__(self, context):
  self.current=context; self.saved=[]; self.cancelled=[]; self.transitions=[]
 def load_checkpoint(self, key):
  assert key==self.current.context_id
  return self.current
 def save_checkpoint(self, context):
  self.saved.append(context); self.current=context
 def check_interruption(self, key): return False
 def update_progress(self, context, next_state, percentage, message):
  self.transitions.append(next_state.name)
  result=context.evolve(state=next_state)
  self.save_checkpoint(result)
  return result
 def rollback(self, key): return self.current
 def cancel(self, context):
  result=context.evolve(state=models.GenerationState.FAILED)
  self.cancelled.append(result)
  return result

class EmptyBlueprint:
 def sudo(self): return self
 def search(self, *a, **k): return None

class MemoryEvents:
 def __init__(self): self.rows=[]
 def sudo(self): return self
 def create(self, row): self.rows.append(copy.deepcopy(row))

class Env(dict):
 context={'nexora_review_simulated':True}
 cr=object()

NS=types.SimpleNamespace
source_names={normalize(ADDON/p):p for p in expected}
results=[]
for case, matches in [('matching',True), ('mismatched_rendered_files',False)]:
 workspace=fixture.MemoryWorkspace()
 original=fixture.synthetic_artifact().evolve(
  requirements=models.RequirementModel(raw_input='Offline F02 fresh generation', goals=['Home'], capabilities=['leads']),
  generation_metadata={'modular_blueprint':{'rendering':{'strategy':'none'}}})
 original_snapshot=dataclasses.asdict(original)
 original_identity=diagnostics.artifact_identity(original)
 context=models.GenerationContext(context_id='OFFLINE-F02-FRESH', artifact=original,
  state=models.GenerationState.PENDING,
  metadata={key:{'old_observation':True} for key in ('build_acceptance','browser_validation','final_acceptance','preview_runtime')})
 input_snapshot=dataclasses.asdict(context)
 state=InMemoryState(context)
 emitted=[]; executions=[]; observations=[]; provider_requests=[]; requests=[]; tools_used=[]
 active={'artifact':original, 'browser_boundary':False}
 def rendered_files(root):
  assert str(root)==str(workspace.root)
  value=workspace.identity(root)
  # The only fault injection: synthetic filesystem observation after preview.
  return '0'*64 if active['browser_boundary'] and not matches else value
 diagnostics.rendered_files_identity=rendered_files
 def before_execute(name, artifact):
  active['artifact']=artifact
  observations.append((name, diagnostics.artifact_identity(artifact)))
  if name=='DesignOrchestrationEngine':
   assert all(state.current.metadata.get(key)=={} for key in
              ('build_acceptance','browser_validation','final_acceptance','preview_runtime'))
 def after_execute(name, result):
  executions.append((name,result))
  if name=='PreviewEngine': active['browser_boundary']=True
 session=NS(id=-2, workspace_id=NS(workspace_path=str(workspace.root)), active_version_id=None)
 session.exists=lambda:True
 record=NS(id=-3)
 preview=NS(preview_url='http://synthetic.invalid/', process_id=1, allocated_port=1, launcher_type='vite')
 def browser_execute(request):
  assert request.namespace=='nexora.provider.playwright'
  assert request.payload['action']=='validate' and request.payload['routes']==['/']
  provider_requests.append(copy.deepcopy(vars(request)))
  observations.append(('synthetic_browser', diagnostics.artifact_identity(active['artifact'])))
  return NS(success=True,error=None,data={'status':'passed','routes':[{
   'route':'/','success':True,'presentation':{'horizontal_overflow':False,'images':[]}}]})
 def render(operation, **kwargs):
  assert operation=='process_blueprint' and kwargs['provider_name']=='react'
  observations.append(('renderer_io',diagnostics.artifact_identity(active['artifact'])))
  assert len(kwargs['renderer_assets'])==3
  return {'status':'success','provider':'react',
          'project_structure':copy.deepcopy(fixture.synthetic_artifact().design['project_structure'])}
 def install(path):
  assert path==str(workspace.root)
  observations.append(('install_io',diagnostics.artifact_identity(active['artifact'])))
  return {'success':True,'exit_code':0}
 def build(path):
  assert path==str(workspace.root)
  observations.append(('build_io',diagnostics.artifact_identity(active['artifact'])))
  return {'success':True,'exit_code':0,'dist_present':True,'dist_path':'synthetic-dist'}
 def start_preview(session_arg,path):
  assert session_arg is session and path==str(workspace.root)
  return {'status':'healthy','launcher':'vite','url':preview.preview_url,'host':'synthetic.invalid',
          'port':1,'pid':1,'health':'healthy'}
 def tool_execute(namespace,*args):
  tools_used.append(namespace)
  assert namespace in {'mcp.page_reviewer','mcp.section_reviewer','mcp.crosspage_reviewer',
                       'mcp.business_goal_reviewer','mcp.brand_reviewer','mcp.design_reviewer'}
  return []
 review_rows=MemoryEvents()
 env=Env({
  'nexora.project_blueprint':EmptyBlueprint(),
  'nexora.builder_session':NS(browse=lambda key:session if key==-2 else None),
  'nexora.runtime':NS(search=lambda *a,**k:record),
  'nexora.preview_runtime':NS(search=lambda *a,**k:preview),
  'nexora.preview_service':NS(check_health=lambda rt:'healthy',start_workspace_preview=start_preview),
  'nexora.provider.playwright':NS(execute=browser_execute),
  'nexora.runtime_event':review_rows,
  'nexora.design_orchestrator':NS(execute_operation=render,validate_design=lambda bp:{'issues':[]}),
  'nexora.dependency_installer_service':NS(install_project=install,build_project=build),
 })
 def route_request(**kw):
  requests.append(copy.deepcopy(kw))
  if kw['task_type']=='supervisor_prepare':
   return {'response':json.dumps({'is_valid':True,'instruction':'','rejection_reason':''})}
  assert kw['task_type']=='supervisor_evaluate'
  return {'response':json.dumps({'satisfies_requirements':True,'findings':[],'improvement_instruction':''})}
 orchestrator=NS(env=env,route_request=route_request)
 class FakeRuntime:
  def __init__(self, **kw):
   self.env=kw['env']; self.metadata=NS(session_id=kw['session_id']); self.workspace=workspace
   self.tools=NS(execute=tool_execute)
   self.hooks=NS(before_state_transition=lambda *a:None,after_state_transition=lambda *a:None,
                 before_execute=before_execute,after_execute=after_execute)
  def get_scoped_view(self, engine_type): return self
 runtime_module.GenerationRuntime=FakeRuntime
 bus=bus_module.PipelineEventBus();bus.subscribe(NS(handle=emitted.append))
 pipeline=pipeline_module.WebsiteGenerationPipeline(orchestrator,state,bus)
 coordinator=coordinator_module.GenerationCoordinator.__new__(coordinator_module.GenerationCoordinator)
 coordinator.orchestrator=orchestrator;coordinator.state_manager=state;coordinator.event_bus=bus;coordinator.pipeline=pipeline
 call_path=[]; executed_lines=set()
 def trace(frame,event,arg):
  filename=normalize(frame.f_code.co_filename)
  if filename in source_names:
   relative=source_names[filename]
   if event=='call':
    item=(relative,frame.f_code.co_name,frame.f_code.co_firstlineno)
    if item not in call_path:call_path.append(item)
   elif event=='line':executed_lines.add((relative,frame.f_lineno))
  return trace
 output=None;early_error=None
 sys.settrace(trace)
 try:
  output=coordinator.start_generation(original.requirements.raw_input,session,context.context_id,mode='FULL')
 except ValueError as exc:
  early_error=str(exc)
 finally:sys.settrace(None)
 assert not violations, violations
 assert dataclasses.asdict(original)==original_snapshot and dataclasses.asdict(context)==input_snapshot
 failures=[(name,result.error) for name,result in executions if not result.success]
 assert executions, 'No pipeline execution'
 optimized=[result.artifact for name,result in executions if name=='OptimizationEngine']
 assert len(optimized)==1, (early_error,failures)
 optimized=optimized[0];identity=diagnostics.artifact_identity(optimized)
 assert identity!=original_identity
 assert len(optimized.assets.images)==len(optimized.assets.icons)==1
 assert optimized.component_tree.dependencies==['react','react-dom']
 assert 'optional' not in optimized.content.pages['/']['metadata']
 assert 'materialize' in workspace.operations, (early_error,failures)
 assert 'Synthetic canonical copy.' in workspace.files['src/pages/index.tsx']
 snapshot=json.loads(workspace.files['.nexora/workspace_meta.json'])
 assert snapshot['content']==dataclasses.asdict(optimized.content)
 assert snapshot['assets']==dataclasses.asdict(optimized.assets)
 assert snapshot['component_tree']==dataclasses.asdict(optimized.component_tree)
 start=next(i for i,item in enumerate(observations) if item[0]=='DesignOrchestrationEngine')
 assert all(value==identity for name,value in observations[start:])
 browser_results=[result for name,result in executions
                  if name=='ValidationEngine' and result.artifact.validation.browser_validation.get('ran')]
 assert browser_results, (early_error,failures)
 for result in browser_results:
  evidence=result.artifact.validation.browser_validation
  assert evidence['artifact_identity']==identity and evidence['identity_verified'] is matches
  assert result.success is matches
  assert result.artifact.validation.final_acceptance['accepted'] is matches
  assert result.artifact.generation_metadata['rendered_artifact_identity']==identity
  assert result.metadata['requirements_fulfillment']['capabilities_audit']==[{'capability':'leads','fulfilled':None}]
 evaluates=[r for r in requests if r['task_type']=='supervisor_evaluate']
 if matches:
  assert early_error is None and output.state is models.GenerationState.COMPLETED, (early_error,failures)
  assert output.metadata['supervisor_accepted'] is True
  assert output.metadata['supervisor_review']['decision']=='accepted'
  assert len(evaluates)==len(browser_results)==len(provider_requests)==1
  payload=json.loads(evaluates[0]['prompt'])
  assert payload['artifact_identity']==payload['rendered_identity']==payload['browser_identity']==identity
  assert payload['requirements_fulfillment']['capabilities_audit']==[{'capability':'leads','fulfilled':None}]
  assert payload['observable_requirements']['passed'] is True
  assert len(state.transitions)==20 and state.transitions[-1]=='DEPLOYMENT_READY'
  assert ('services/generation/core/generation_coordinator.py',566) in executed_lines
  assert any(e.event_type=='GenerationCompleted' for e in emitted)
 else:
  assert output is None and early_error=='Engine execution failed: Final acceptance failed', (early_error,failures)
  assert len(browser_results)==len(provider_requests)==2
  assert not any(e.event_type=='GenerationCompleted' for e in emitted)
  assert any(e.event_type=='GenerationFailed' for e in emitted)
  assert state.cancelled and all(c.state is models.GenerationState.FAILED for c in state.cancelled)
  assert all(c.metadata.get('supervisor_accepted') is not True for c in state.saved+state.cancelled)
  assert not any(c.artifact.validation.browser_validation.get('identity_verified') is True for c in state.saved+state.cancelled)
  assert not any(json.loads(row['message'])['review_result'].get('decision')=='accepted' for row in review_rows.rows)
  for request in evaluates:
   assert json.loads(request['prompt'])['observable_requirements']['passed'] is False
 # Deep-copy independence: mutate optimized descendants only after path assertions.
 optimized.assets.images[0]['metadata']['labels'].append('optimized-only')
 optimized.assets.icons[0]['metadata']['variants'].append('optimized-only')
 optimized.component_tree.nodes[0]['metadata']['tags'].append('optimized-only')
 optimized.component_tree.editor_props['inst_synthetic']['style']['nested'].append('optimized-only')
 optimized.content.pages['/']['metadata']['nested']['tags'].append('optimized-only')
 assert dataclasses.asdict(original)==original_snapshot
 required={'start_generation','run','_materialize_provider_output','_execute_browser_validation',
           '_compute_final_acceptance','observable_requirements','artifact_identity','_run_build_acceptance','_run_preview_runtime'}
 assert required <= {item[1] for item in call_path}
 results.append({'case':case,'status':'PASS','initial_state':'PENDING','mode':'FULL',
  'original_identity':original_identity,'optimized_identity':identity,
  'rendered_files_identity':workspace.identity(workspace.root),
  'disposition':'COMPLETED / supervisor accepted' if matches else early_error,
  'identity_verified':[r.artifact.validation.browser_validation['identity_verified'] for r in browser_results],
  'final_acceptance':[r.artifact.validation.final_acceptance['accepted'] for r in browser_results],
  'browser_calls':len(provider_requests),'supervisor_evaluate_calls':len(evaluates),
  'capability_fulfillment':None,'caller_nested_input_unchanged':True,
  'transitions':state.transitions,'observations':observations,'review_tools':tools_used,
  'materialized_files':sorted(workspace.files),'actual_source_call_path':call_path})

after={p:sha((ADDON/p).read_bytes()) for p in expected}
assert after==expected
assert not violations
assert not any(name=='odoo' or name.startswith('odoo.') for name in sys.modules)
print(json.dumps({'marker':'NEXORA-COORD-20261114-F02-FRESH-GENERATION-OFFLINE-01',
 'result':'PASS','scope':'Synthetic offline only; PAUSED_PENDING_RECONCILIATION; F01 excluded',
 'cases':results,'guards':{'violations':violations,'source_read_count':len(reads),'odoo_imported':False,
 'application_bootstrap':False,'real_runtime_io':False},
 'mocked_boundaries':['12 pre-F02 stages','runtime handles/hooks','checkpoint/progress storage',
 'ORM records/events','render provider response','workspace adapter/files identity observation',
 'review tools','dependency install/build responses','preview service responses',
 'synthetic Playwright observation','Supervisor inference responses','unused photo downloader forbidden'],
 'loader_ast_sha256':loader_original_sha,'source_before_sha256':expected,'source_after_sha256':after},sort_keys=True))

