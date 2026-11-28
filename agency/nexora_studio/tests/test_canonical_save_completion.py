"""F03 offline: real service/coordinator/savepoint/event owners; synthetic ORM.

No PostgreSQL connection, inference, filesystem materialization or processes.
"""
import copy
import importlib.util
import json
import socket
import subprocess
import sys
import threading
import types
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0,str(ROOT/'community/odoo'))
from odoo.tools import config
import odoo.modules.module as modules
config.parse_config(['-c',str(ROOT/'configs/dev.conf')]); modules.initialize_sys_path()
import psycopg2
from odoo.sql_db import BaseCursor
from odoo.addons.nexora_studio.services.builder_session_service import BuilderSessionService, _CanonicalArtifactSaveError
from odoo.addons.nexora_studio.models.builder_session import BuilderSession
from odoo.addons.nexora_studio.services.generation.core.generation_context import (
    GenerationContext,GenerationState,WebsiteGenerationArtifact,Content,Assets,ArchitectureModel,
)
from odoo.addons.nexora_studio.services.generation.core.generation_coordinator import GenerationCoordinator
from odoo.addons.nexora_studio.services.generation.core.generation_state_manager import GenerationStateManager
from odoo.addons.nexora_studio.services.generation.events.pipeline_event_bus import PipelineEventBus
from odoo.addons.nexora_studio.services.generation.events.events import (
    StateTransitionStarted,StateTransitionCompleted,GenerationCompleted,GenerationFailed,
)
from odoo.addons.nexora_studio.services.generation.events.subscribers.progress_subscriber import ProgressSubscriber
from odoo.addons.nexora_studio.services.generation.events.subscribers.streaming_subscriber import StreamingSubscriber
from odoo.addons.nexora_studio.services.generation.streaming.streaming_service import StreamingService

COORD = 'odoo.addons.nexora_studio.services.generation.core.generation_coordinator.GenerationCoordinator'
RUNTIME = 'odoo.addons.nexora_studio.services.generation.core.generation_runtime.GenerationRuntime'
POISON = 'synthetic-private-prompt password=do-not-retain'


class MemoryCursor(BaseCursor):
    """Runs Odoo's actual flushing savepoint against simulated SQL/state only."""
    def __init__(self,state,fault=None):
        super().__init__()
        self.state=state; self.fault=fault; self.log=[]; self.snapshots={}
        self.flush_count=0; self.db_error_seen=False; self.orm_after_db_error=0

    def orm(self,operation):
        if self.db_error_seen:
            self.orm_after_db_error+=1
            raise AssertionError('ORM used after simulated database error')
        self.log.append(operation)

    def database_error(self):
        self.db_error_seen=True
        raise psycopg2.errors.InFailedSqlTransaction(POISON)

    def flush(self):
        self.flush_count+=1; self.log.append('flush')
        if self.fault=='open_db' and self.flush_count==1: self.database_error()
        if self.fault=='open_value' and self.flush_count==1: raise ValueError(POISON)
        if self.flush_count==2:
            if self.fault=='flush_db': self.database_error()
            if self.fault=='flush_value': raise ValueError(POISON)

    def clear(self):
        self.log.append('clear')

    def execute(self,query,params=None,log_exceptions=True):
        operation=query.split(' "')[0]; name=query.split('"')[1]
        self.log.append(operation)
        if operation=='SAVEPOINT': self.snapshots[name]=copy.deepcopy(self.state)
        elif operation=='ROLLBACK TO SAVEPOINT':
            if self.fault=='cleanup': raise RuntimeError('Synthetic cleanup failure')
            self.state.clear(); self.state.update(copy.deepcopy(self.snapshots[name]))
        elif operation=='RELEASE SAVEPOINT': self.snapshots.pop(name)
        else: raise AssertionError('Unexpected synthetic SQL')


class Record:
    def __init__(self,fixture,kind,key=None):
        object.__setattr__(self,'fixture',fixture); object.__setattr__(self,'kind',kind); object.__setattr__(self,'key',key)

    @property
    def data(self):
        state=self.fixture.cr.state
        return state[self.kind] if self.key is None else state[self.kind][self.key]

    @property
    def env(self): return self.fixture.env

    def __getattr__(self,key):
        if key=='active_version_id':
            identifier=self.data.get(key)
            return Record(self.fixture,'versions',identifier) if identifier else False
        if key=='parent_version_id':
            identifier=self.data.get(key)
            return Record(self.fixture,'versions',identifier) if identifier else False
        try: return self.data[key]
        except KeyError: raise AttributeError(key) from None

    def __setattr__(self,key,value):
        self.fixture.cr.orm('set:'+key)
        self.data[key]=value

    def write(self,values):
        self.fixture.cr.orm('write:'+','.join(values))
        self.data.update(values)
        if 'active_version_id' in values:
            if self.fixture.cr.fault in ('pointer_value','cleanup'): raise ValueError(POISON)
            if self.fixture.cr.fault=='pointer_db': self.fixture.cr.database_error()

    def exists(self): return self
    def ensure_one(self): pass
    def __iter__(self): return iter([self])


class Versions:
    def __init__(self,fixture): self.fixture=fixture; self.create_count=0
    def create(self,values):
        cr=self.fixture.cr; cr.orm('version_create'); self.create_count+=1
        if cr.fault=='create_value': raise ValueError(POISON)
        if cr.fault=='create_db': cr.database_error()
        identifier=max(cr.state['versions'],default=10)+1
        cr.state['versions'][identifier]={**copy.deepcopy(values),'id':identifier,
            'version_uuid':'synthetic-'+str(identifier),'version_number':values.get('version_number',1)}
        return Record(self.fixture,'versions',identifier)
    def search(self,*args,**kwargs):
        self.fixture.cr.orm('version_search')
        parent=args[0][0][2]
        children=[i for i,v in self.fixture.cr.state['versions'].items() if v.get('parent_version_id')==parent]
        return Record(self.fixture,'versions',max(children)) if children else False


class Events:
    def __init__(self,fixture): self.fixture=fixture
    def sudo(self): return self
    def create(self,values):
        self.fixture.cr.orm('event_create')
        self.fixture.cr.state['events'].append(copy.deepcopy(values))
    def search(self,*a,**kw):
        self.fixture.cr.orm('review_search')
        matches=[e for e in self.fixture.cr.state['events'] if e.get('runtime_type')=='generation_review']
        return NS(message=matches[-1]['message']) if matches else False


class Fixture:
    def __init__(self,fault=None,previous=True,mode='FULL',accept=True):
        self.mode=mode; self.accept=accept; self.stream=[]; self.native=[]; self.calls=[]
        previous_version={'id':10,'name':'Previous canonical','version_uuid':'synthetic-old',
            'version_number':1,'parent_version_id':False,'approval_status':'rejected',
            'content_data':'{"prior":"untouched"}','assets_data':'{"prior":"assets"}',
            'theme_data':'{}','layout_data':'{}','component_tree_data':'{}'}
        state={'session':{'id':-903,'session_uuid':'f03-synthetic','status':'developer_review',
            'generation_attempts':0,'builder_configuration_id':NS(id=-1),'active_version_id':10 if previous else False,
            'workspace_id':NS(workspace_path='/synthetic-no-io'),
            'completed_stages':0,'total_stages':20,'current_stage':'Ready','progress_percent':0},
            'versions':{10:previous_version} if previous else {},'events':[], 'plan':{'status':'validated'}}
        self.cr=MemoryCursor(state,fault); self.session=Record(self,'session')
        self.old=copy.deepcopy(state['versions'])
        self.versions=Versions(self); events=Events(self)
        self.env=type('Env',(dict,),{})(context={'nexora_review_simulated':True})
        self.env.context={'nexora_review_simulated':True}; self.env.cr=self.cr
        plan=Record(self,'plan')
        self.env.update({'nexora.builder_configuration_service':NS(validate_configuration=lambda *a:None),
            'nexora.builder.workspace.version':self.versions,'nexora.runtime_event':events,
            'nexora.execution_plan':NS(sudo=lambda:NS(search=lambda *a,**k:plan)),
            'nexora.builder_session':NS(sudo=lambda:NS(browse=lambda *a:self.session))})
        def inference(task_type,prompt,parameters):
            self.calls.append(task_type)
            return {'response':json.dumps({'is_valid':True} if task_type=='supervisor_prepare' else
                {'satisfies_requirements':self.accept,'findings':[]})}
        self.orchestrator=NS(env=self.env,route_request=inference)
        self.env['nexora.ai_provider_manager']=self.orchestrator
        self.bus=PipelineEventBus()
        def capture(event):
            self.cr.log.append('event:'+event.event_type)
            self.native.append((event,self.session.active_version_id.id if self.session.active_version_id else False))
        self.bus.subscribe(NS(handle=capture))
        streaming=object.__new__(StreamingService)
        streaming._lock=threading.Lock(); streaming.replay_buffers={}; streaming.active_sessions={}
        streaming.MAX_BUFFER_SIZE=100
        streaming.metrics={'active_streams':1,'completed_streams':0,'cancelled_streams':0}
        transport=NS(send=lambda payload:self.stream.append(copy.deepcopy(payload)))
        stream_session=NS(transport=transport,disconnect=lambda:None,last_event_id=None)
        streaming.active_sessions['f03-synthetic']=[stream_session]
        subscriber=object.__new__(StreamingSubscriber); subscriber.streaming_service=streaming
        self.bus.subscribe(subscriber,30); self.bus.subscribe(ProgressSubscriber(self.env),40)
        self.artifact=WebsiteGenerationArtifact(content=Content(pages={'/':{'sections':[{'type':'Content','body':'Synthetic current artifact.'}]}}),
            assets=Assets(images=[{'id':'synthetic','content':'<svg/>'}]),
            architecture=ArchitectureModel(component_hierarchy={'home':{'type':'page','path':'/','sections':['Content']}}))
        self.service=NS(env=self.env,_lock_generation_session=lambda s:s,_ensure_generation_workspace=lambda s:None,
            _resolve_session_requirements=lambda *a:'Synthetic F03',_update_session_health_and_state=lambda s:None)
        self.service._emit_event=lambda s,kind,message,**k:events.create({'event_type':kind,'message':message})
        for name in ('transition_state','_persist_canonical_version','_report_canonical_save_failure','run_generation'):
            setattr(self.service,name,lambda *a,_name=name,**k:getattr(BuilderSessionService,_name)(self.service,*a,**k))
        self.env['nexora.builder_session_service']=self.service

    def coordinator(self,orchestrator):
        coordinator=object.__new__(GenerationCoordinator)
        coordinator.orchestrator=orchestrator; coordinator.event_bus=self.bus
        coordinator.state_manager=GenerationStateManager()
        start=GenerationState.WORKSPACE_PREPARED if self.mode=='MUTATION' else GenerationState.PENDING
        coordinator.state_manager.save_checkpoint(GenerationContext('f03-synthetic',artifact=self.artifact,state=start))
        coordinator._inject_planner_blueprint=lambda c,s:c
        def pipeline(context,runtime):
            common={'session_id':'-903','generation_id':context.context_id,'correlation_id':context.context_id}
            self.bus.publish(StateTransitionCompleted(**common,current_state='CODE_GENERATION_COMPLETED',
                metadata={'completed_steps':16,'total_steps':20}))
            self.bus.publish(StateTransitionStarted(**common,current_state='PREVIEW_READY',next_state='DEPLOYMENT_READY'))
            self.bus.publish(StateTransitionCompleted(**common,current_state='DEPLOYMENT_READY',
                metadata={'completed_steps':20,'total_steps':20}))
            return context.evolve(state=GenerationState.COMPLETED)
        coordinator.pipeline=NS(run=pipeline)
        return coordinator

    def run(self,action=False):
        with patch(COORD,side_effect=self.coordinator),patch(RUNTIME,return_value=NS()):
            return BuilderSession.action_run_generation(self.session) if action else self.service.run_generation(self.session,mode=self.mode)


class CanonicalSaveCompletion(unittest.TestCase):
    def assert_failed_save(self,fixture,result,previous=10):
        self.assertEqual(result['status'],'error'); self.assertEqual(result['error_code'],'canonical_persistence_failed')
        self.assertEqual(fixture.session.status,'failed')
        self.assertEqual(fixture.session.current_stage,'Canonical persistence failed')
        self.assertEqual(fixture.cr.state['versions'],fixture.old)
        self.assertEqual(fixture.cr.state['session']['active_version_id'],previous)
        self.assertEqual(result['persistence']['previous_version_id'],previous)
        self.assertFalse(result['persistence']['business_commit_confirmed'])
        self.assertNotIn(POISON,json.dumps(result))
        self.assertFalse(any(e.event_type=='GenerationCompleted' or e.current_state=='DEPLOYMENT_READY' for e,_ in fixture.native))
        self.assertNotIn('generation-completed',[p['event'] for p in fixture.stream])
        self.assertNotIn('DEPLOYMENT_READY',[p['state'] for p in fixture.stream])
        self.assertIn('generation-failed',[p['event'] for p in fixture.stream])
        self.assertNotIn('generation.completed',[e['event_type'] for e in fixture.cr.state['events']])
        self.assertEqual(fixture.cr.state['plan']['status'],'failed')

    def test_success_saves_new_version_before_completion_transport(self):
        f=Fixture(); result=f.run(action=True)
        self.assertEqual(result['status'],'success'); self.assertEqual(f.session.active_version_id.id,11)
        self.assertEqual(f.cr.state['versions'][10],f.old[10])
        self.assertIn('Synthetic current artifact.',f.session.active_version_id.content_data)
        self.assertEqual(f.session.active_version_id.parent_version_id.id,10)
        terminal=[(e,pointer) for e,pointer in f.native if e.event_type=='GenerationCompleted' or e.current_state=='DEPLOYMENT_READY']
        self.assertEqual(len(terminal),2)
        self.assertTrue(all(pointer==11 and e.metadata['canonical_version_id']==11 for e,pointer in terminal))
        self.assertTrue(all(e.metadata['business_commit_confirmed'] is False for e,pointer in terminal))
        self.assertEqual(f.calls,['supervisor_prepare','supervisor_evaluate'])
        self.assertLess(f.cr.log.index('version_create'),f.cr.log.index('write:active_version_id'))
        self.assertLess(f.cr.log.index('RELEASE SAVEPOINT'),f.cr.log.index('event:GenerationCompleted'))
        ordinary=[pointer for event,pointer in f.native if event.current_state=='CODE_GENERATION_COMPLETED']
        self.assertEqual(ordinary,[10])

    def test_prewrite_failure_keeps_previous_and_accepted_review(self):
        f=Fixture('create_value'); result=f.run(action=True)
        self.assert_failed_save(f,result)
        self.assertEqual(result['review']['decision'],'accepted')
        self.assertEqual(f.versions.create_count,1)

    def test_failure_without_prior_version_fabricates_nothing(self):
        f=Fixture('create_value',previous=False); self.assert_failed_save(f,f.run(),False)

    def test_pointer_failure_rolls_back_version_and_pointer(self):
        f=Fixture('pointer_value'); self.assert_failed_save(f,f.run())
        self.assertIn('ROLLBACK TO SAVEPOINT',f.cr.log); self.assertIn('clear',f.cr.log)

    def test_exit_flush_failure_rolls_back_version_and_pointer(self):
        f=Fixture('flush_value'); result=f.run(); self.assert_failed_save(f,result)
        self.assertEqual(result['persistence']['phase'],'savepoint_flush')

    def test_serialization_failure_is_bounded_and_does_not_create(self):
        f=Fixture(); f.artifact=f.artifact.evolve(content=Content(pages={'/':{'bad':object()}}))
        result=f.run(); self.assert_failed_save(f,result)
        self.assertEqual(result['persistence']['phase'],'serialization'); self.assertEqual(f.versions.create_count,0)

    def test_database_abort_never_continues_orm_or_returns_success(self):
        for fault in ('create_db','pointer_db','flush_db','open_db'):
            with self.subTest(fault=fault):
                f=Fixture(fault)
                with self.assertRaises(psycopg2.Error): f.run()
                self.assertEqual(f.cr.orm_after_db_error,0)
                self.assertNotIn('generation-completed',[p['event'] for p in f.stream])
                self.assertEqual(f.cr.state['versions'],f.old)

    def test_unsafe_savepoint_open_or_cleanup_propagates(self):
        for fault in ('open_value','cleanup'):
            with self.subTest(fault=fault):
                f=Fixture(fault)
                with self.assertRaises(_CanonicalArtifactSaveError) as error: f.run()
                self.assertFalse(error.exception.can_report)
                self.assertNotIn('generation-completed',[p['event'] for p in f.stream])
                self.assertNotEqual(f.session.status,'completed')

    def test_rejected_artifact_retention_success_keeps_review_policy(self):
        f=Fixture(accept=False); result=f.run()
        self.assertEqual(result['status'],'error'); self.assertEqual(f.session.status,'failed')
        self.assertEqual(f.session.active_version_id.approval_status,'rejected')
        self.assertNotIn('generation-completed',[p['event'] for p in f.stream])

    def test_rejected_artifact_save_failure_preserves_old_canonical(self):
        f=Fixture('pointer_value',accept=False); result=f.run(); self.assert_failed_save(f,result)
        self.assertEqual(result['review']['decision'],'rejected')

    def test_manual_remains_unapproved(self):
        f=Fixture(mode='MANUAL'); result=f.run()
        self.assertEqual(result['status'],'error'); self.assertEqual(f.session.active_version_id.approval_status,'pending')
        self.assertEqual(f.calls,['supervisor_prepare'])

    def test_mutation_does_not_create_version_or_supervisor_approval(self):
        f=Fixture(mode='MUTATION'); self.assertIs(f.run(),True)
        self.assertEqual(f.versions.create_count,0); self.assertEqual(f.session.active_version_id.id,10)
        self.assertEqual(f.calls,[])
        self.assertNotIn('generation-completed',[p['event'] for p in f.stream])

    def test_mutation_retains_failed_status_and_drops_terminal_projection(self):
        f=Fixture(mode='MUTATION'); f.cr.state['session']['status']='failed'; f.run()
        self.assertEqual(f.session.status,'failed'); self.assertEqual(f.session.current_stage,'Supervisor review failed')
        self.assertEqual(f.versions.create_count,0)
        self.assertFalse(any(e.current_state=='DEPLOYMENT_READY' for e,_ in f.native))

    def test_property_mutation_and_undo_redo_preserve_prior_content_and_verdict(self):
        for approval in ('rejected','pending','approved'):
            with self.subTest(approval=approval):
                f=Fixture(); f.cr.state['versions'][10]['approval_status']=approval
                f.cr.state['versions'][10]['layout_data']=json.dumps({'home':{'type':'page','section_instances':['inst_synthetic']}})
                f.service.run_generation=lambda *a,**k:f.calls.append(k['mode']) or True
                f.service._materialize_theme_tokens=lambda *a:True
                self.assertIs(BuilderSessionService.apply_property_mutation(f.service,f.session,'inst_synthetic','max_width','narrow'),True)
                version=f.session.active_version_id
                self.assertEqual(version.content_data,f.old[10]['content_data'])
                self.assertEqual(version.assets_data,f.old[10]['assets_data'])
                self.assertEqual(version.approval_status,approval if approval in ('rejected','pending') else 'auto_committed')
                self.assertIs(BuilderSessionService.undo_mutation(f.service,f.session),True)
                self.assertEqual(f.session.active_version_id.id,10)
                self.assertIs(BuilderSessionService.redo_mutation(f.service,f.session),True)
                self.assertEqual(f.session.active_version_id.id,11)
                self.assertEqual(f.calls,['MUTATION']*3)

    def test_property_save_failure_escapes_to_enclosing_boundary(self):
        f=Fixture('pointer_value')
        f.cr.state['versions'][10]['layout_data']=json.dumps({'home':{'section_instances':['inst_synthetic']}})
        old=copy.deepcopy(f.cr.state['versions'])
        with self.assertRaises(ValueError),f.cr.savepoint():
            BuilderSessionService.apply_property_mutation(f.service,f.session,'inst_synthetic','max_width','narrow')
        self.assertEqual(f.cr.state['versions'],old); self.assertEqual(f.session.active_version_id.id,10)

    def test_theme_database_refresh_error_is_not_swallowed(self):
        f=Fixture(); f.service._materialize_theme_tokens=lambda *a:True
        f.service.run_generation=lambda *a,**k:f.cr.database_error()
        with self.assertRaises(psycopg2.Error),f.cr.savepoint():
            BuilderSessionService.apply_theme_mutation(f.service,f.session,'font_heading','Inter')
        self.assertEqual(f.cr.orm_after_db_error,0); self.assertEqual(f.cr.state['versions'],f.old)

    def test_theme_success_and_non_sql_refresh_contract_unchanged(self):
        for fail_refresh in (False,True):
            with self.subTest(fail_refresh=fail_refresh):
                f=Fixture(); f.service._materialize_theme_tokens=lambda *a:True
                def refresh(*a,**k):
                    if fail_refresh: raise ValueError('Synthetic refresh failure')
                    return True
                f.service.run_generation=refresh
                self.assertIs(BuilderSessionService.apply_theme_mutation(f.service,f.session,'font_heading','Inter'),True)
                self.assertEqual(f.session.active_version_id.approval_status,'rejected')
                self.assertEqual(f.session.active_version_id.content_data,f.old[10]['content_data'])


def offline_adapter():
    """Load the actual adapter with its HTTP/settings boundary replaced."""
    package=types.ModuleType('f03_offline_adapters'); package.__path__=[]
    client_module=types.ModuleType('f03_offline_adapters.odoo_client')
    client_module.get_odoo_client=lambda:None
    spec=importlib.util.spec_from_file_location('f03_offline_adapters.execution_adapter',
        ROOT/'nexora-console/backend/adapters/execution_adapter.py')
    module=importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules,{'f03_offline_adapters':package,
            'f03_offline_adapters.odoo_client':client_module}):
        spec.loader.exec_module(module)
    return module


class ExecutionProjection(unittest.TestCase):
    def project(self,result):
        module=offline_adapter()
        client=NS(is_connected=lambda:True,call=lambda *a,**k:result)
        with patch.object(module,'get_odoo_client',return_value=client):
            return module.ExecutionAdapter().start_execution(-903)

    def test_persistence_failure_is_not_mislabeled_as_review_failure(self):
        f=Fixture('create_value'); original=f.run(action=True); result=self.project(original)
        self.assertEqual(result['error_code'],'canonical_persistence_failed')
        self.assertEqual(result['review']['decision'],'accepted')
        self.assertNotIn('Supervisor review failed',result['error'])

    def test_failure_projection_drops_unrestricted_fields(self):
        result=self.project({'status':'error','error_code':'canonical_persistence_failed','error':POISON,
            'persistence':{'status':'failed','phase':'version_create','raw_response':POISON,'business_commit_confirmed':False}})
        self.assertNotIn(POISON,json.dumps(result)); self.assertNotIn('raw_response',result['persistence'])

    def test_normal_success_and_unverified_error_contract_unchanged(self):
        self.assertEqual(self.project({'status':'success','review':{'decision':'accepted','contract_valid':True}})['status'],'success')
        self.assertEqual(self.project({'status':'success'})['status'],'error')


class CompletionGate(unittest.TestCase):
    def test_opt_in_bounded_gate_and_default_behavior(self):
        bus=PipelineEventBus(); seen=[]; bus.subscribe(NS(handle=seen.append))
        common={'session_id':'-1','generation_id':'synthetic','correlation_id':'synthetic'}
        bus.publish(GenerationCompleted(**common,current_state='COMPLETED'))
        self.assertEqual(len(seen),1); seen.clear(); bus.defer_completion()
        for i in range(100):
            bus.publish(StateTransitionStarted(**common,current_state='PREVIEW_READY',next_state='DEPLOYMENT_READY'))
            bus.publish(StateTransitionCompleted(**common,current_state='DEPLOYMENT_READY',metadata={'attempt':i}))
            bus.publish(GenerationCompleted(**common,current_state='COMPLETED'))
        self.assertEqual(len(bus._deferred_completion),3); self.assertEqual(seen,[])
        bus.release_completion(11); bus.release_completion(11)
        self.assertEqual(len(seen),3); self.assertEqual(seen[1].metadata['attempt'],99)
        bus.defer_completion(); bus.publish(GenerationCompleted(**common,current_state='COMPLETED'))
        bus.publish(GenerationFailed(**common,current_state='FAILED'))
        bus.release_completion(11)
        self.assertEqual(seen[-1].event_type,'GenerationFailed')


if __name__=='__main__':
    with patch.object(socket.socket,'connect',side_effect=AssertionError('No network')), \
         patch.object(subprocess,'Popen',side_effect=AssertionError('No processes')), \
         patch('odoo.modules.registry.Registry.new',side_effect=AssertionError('No database')):
        unittest.main()
