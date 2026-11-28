"""F05 actual read/mutation/history/projection owners with synthetic records."""
import copy,hashlib,importlib.util,json,socket,subprocess,sys,threading,types,unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[4]
def load(name,path):
    spec=importlib.util.spec_from_file_location(name,path);module=importlib.util.module_from_spec(spec)
    sys.modules[name]=module;spec.loader.exec_module(module);return module
prior=load('f05_f03_fixture',Path(__file__).with_name('test_canonical_save_completion.py'))
projection=load('f05_review_projection',ROOT/'nexora-console/backend/utils/runtime_events.py')
from odoo.addons.nexora_studio.models.builder_workspace_version import BuilderWorkspaceVersion as Version
from odoo.addons.nexora_studio.models.builder_session import BuilderSession
from dataclasses import replace


def fixture(accept=True):
    f=prior.Fixture(accept=accept)
    original=f.versions.create
    def create(values):
        version=original(values)
        version.data.setdefault('snapshot_hash',Version._snapshot_digest(version.data))
        version.data.setdefault('change_summary',False)
        return version
    f.versions.create=create
    f.artifact=f.artifact.evolve(architecture=replace(f.artifact.architecture,component_hierarchy={
        'home':{'type':'page','path':'/','sections':['Content'],'section_instances':['inst_synthetic']}}))
    f.run(action=True)
    f.service.run_generation=lambda *a,**k:True
    f.service._materialize_theme_tokens=lambda *a:True
    return f


def evidence(f):
    version=f.session.active_version_id
    if not version:return {'session_id':f.session.id,'version_id':False,'snapshot_valid':False}
    row=version.data
    view=NS(**row);view.session_id=NS(id=row.get('session_id',f.session.id))
    view.ensure_one=lambda:None;view._snapshot_digest=Version._snapshot_digest
    view.get_review_evidence=lambda:Version.get_review_evidence(view)
    session=NS(id=f.session.id,active_version_id=view,ensure_one=lambda:None)
    return BuilderSession.get_current_review_evidence(session)


def client(f):
    def call(model,method,args):
        if method=='get_current_review_evidence':return evidence(f)
        if method=='get_plan_status':return {'status':'completed','session_status':f.session.status,'has_active_version':True}
        raise AssertionError('Unexpected transport')
    def search_read(model,domain,fields,**kwargs):
        identity=domain[-1][2]
        return [{'message':row['message']} for row in reversed(f.cr.state['events'])
            if row.get('runtime_type')=='generation_review' and identity in row['message']][:kwargs.get('limit',20)]
    return NS(call=call,read=lambda *a:[{**f.cr.state['session'],'name':'Synthetic session'}],
              search_read=search_read,is_connected=lambda:True)


class CurrentReview(unittest.TestCase):
    def project(self,f):return projection.session_review_projection(client(f),f.session.id)

    def test_current_reviewed_version_has_own_validated_evidence(self):
        f=fixture();result=self.project(f)
        self.assertEqual(result['activeVersionId'],'11')
        self.assertEqual(result['review']['decision'],'accepted')
        self.assertIs(result['review']['applies_to_current_artifact'],True)
        self.assertEqual(result['review']['canonical_snapshot_hash'],f.session.active_version_id.snapshot_hash)

    def test_property_edit_undo_redo_do_not_borrow_review(self):
        f=fixture();old=copy.deepcopy(f.cr.state['versions'][11]);events=copy.deepcopy(f.cr.state['events'])
        prior.BuilderSessionService.apply_property_mutation(f.service,f.session,'inst_synthetic','max_width','narrow')
        self.assertIsNone(self.project(f)['review']);self.assertEqual(f.session.active_version_id.approval_status,'auto_committed')
        prior.BuilderSessionService.undo_mutation(f.service,f.session)
        self.assertEqual(self.project(f)['review']['decision'],'accepted')
        prior.BuilderSessionService.redo_mutation(f.service,f.session)
        self.assertIsNone(self.project(f)['review'])
        self.assertEqual(f.cr.state['versions'][11],old)
        self.assertEqual([e for e in f.cr.state['events'] if e.get('runtime_type')=='generation_review'],
                         [e for e in events if e.get('runtime_type')=='generation_review'])

    def test_theme_edit_uses_the_same_rule(self):
        f=fixture();prior.BuilderSessionService.apply_theme_mutation(f.service,f.session,'font_heading','Inter')
        self.assertIsNone(self.project(f)['review'])
        prior.BuilderSessionService.undo_mutation(f.service,f.session)
        self.assertEqual(self.project(f)['review']['decision'],'accepted')

    def test_unchanged_current_version_keeps_approval_but_new_noop_does_not_inherit(self):
        f=fixture();self.assertEqual(self.project(f),self.project(f))
        # Same-value theme editing still creates a new version without its own review.
        prior.BuilderSessionService.apply_theme_mutation(f.service,f.session,'font_heading','Inter')
        self.assertIsNone(self.project(f)['review'])

    def test_invalid_rejected_or_missing_review_never_borrows_latest_acceptance(self):
        for kind in ('rejected','invalid','missing'):
            with self.subTest(kind=kind):
                f=fixture();row=f.cr.state['versions'][11]
                review=json.loads(row['change_summary'])['review']
                if kind=='missing':row['change_summary']=False
                else:
                    review.update(decision='rejected' if kind=='rejected' else 'failed',
                        reason='rejected_no_instruction' if kind=='rejected' else 'invalid_contract',
                        contract_valid=kind=='rejected',artifact_review_state='reviewed_rejected' if kind=='rejected' else 'unevaluated')
                    row['approval_status']='rejected' if kind=='rejected' else 'pending'
                    row['change_summary']=json.dumps({'review':review})
                result=self.project(f)
                self.assertTrue(result['review'] is None or result['review']['decision']!='accepted')

    def test_missing_malformed_review_identity_or_snapshot_is_unverified(self):
        for change in ('missing_identity','bad_identity','mismatched_identity','payload_changed','bad_snapshot','malformed_payload','bad_summary'):
            with self.subTest(change=change):
                f=fixture();row=f.cr.state['versions'][11]
                if change in ('missing_identity','bad_identity','mismatched_identity'):
                    review=json.loads(row['change_summary'])['review']
                    review['artifact_identity']=None if change=='missing_identity' else ('0'*64 if change=='mismatched_identity' else 'not-an-identity')
                    row['change_summary']=json.dumps({'review':review})
                elif change=='payload_changed':row['content_data']='{"pages":{}}'
                elif change=='bad_snapshot':row['snapshot_hash']='0'*64
                elif change=='malformed_payload':row['content_data']='[]'
                else:row['change_summary']='not-json'
                self.assertIsNone(self.project(f)['review'])

    def test_other_session_or_conflicting_approval_cannot_apply(self):
        f=fixture();f.cr.state['versions'][11]['session_id']=-999
        self.assertIsNone(self.project(f)['review'])

    def test_current_rejected_version_keeps_its_own_genuine_review(self):
        f=fixture(accept=False);result=self.project(f)
        self.assertEqual(result['review']['decision'],'rejected')
        self.assertEqual(result['review']['artifact_review_state'],'reviewed_rejected')

    def test_latest_unrelated_review_does_not_replace_version_local_evidence(self):
        f=fixture();before=self.project(f)
        event=copy.deepcopy(next(e for e in f.cr.state['events'] if e.get('runtime_type')=='generation_review'))
        payload=json.loads(event['message']);payload['review_result']['artifact_identity']='0'*64
        payload['review_result']['decision']='rejected';payload['review_result']['reason']='rejected_no_instruction'
        event['message']=json.dumps(payload);f.cr.state['events'].append(event)
        self.assertEqual(self.project(f),before)

    def test_missing_corroborating_history_is_unverified(self):
        f=fixture();f.cr.state['events']=[e for e in f.cr.state['events'] if e.get('runtime_type')!='generation_review']
        self.assertIsNone(self.project(f)['review'])

    def test_identical_snapshot_new_version_does_not_inherit_approval(self):
        f=fixture();old=f.session.active_version_id
        values={**old.data,'approval_status':'auto_committed','change_summary':False,'parent_version_id':old.id}
        new=f.versions.create(values);f.session.write({'active_version_id':new.id})
        self.assertEqual(new.snapshot_hash,old.snapshot_hash)
        self.assertIsNone(self.project(f)['review'])
        f=fixture();f.cr.state['versions'][11]['approval_status']='rejected'
        self.assertIsNone(self.project(f)['review'])

    def test_failed_mutation_boundary_preserves_previous_projection(self):
        f=fixture();before=self.project(f);f.cr.fault='pointer_value'
        with self.assertRaises(ValueError),f.cr.savepoint():
            prior.BuilderSessionService.apply_property_mutation(f.service,f.session,'inst_synthetic','max_width','narrow')
        self.assertEqual(self.project(f),before)

    def test_f03_persistence_failure_does_not_create_current_approval(self):
        f=prior.Fixture('create_value');result=f.run(action=True)
        self.assertEqual(result['error_code'],'canonical_persistence_failed')
        self.assertEqual(result['review']['decision'],'accepted')
        self.assertIsNone(self.project(f)['review'])

    def test_absent_owner_or_wrong_transport_context_is_unverified(self):
        for returned in (None,{}, {'session_id':-999,'version_id':11}, {'session_id':-903,'version_id':True}):
            self.assertIsNone(projection.session_review(NS(call=lambda *a:returned),-903))
        self.assertIsNone(projection.session_review(NS(call=lambda *a:1/0),-903))

    def test_snapshot_digest_preserves_existing_algorithm(self):
        for values in ({},{'content_data':' {"pages":{}} '},{'theme_data':False,'layout_data':'{"x":1}'}, {'content_data':17}):
            components=values.get('component_tree_data','{}') or '{}';theme=values.get('theme_data','{}') or '{}'
            assets=values.get('assets_data','{}') or '{}';layout=values.get('layout_data','{}') or '{}';content=values.get('content_data','{}') or '{}'
            expected=hashlib.sha256(f'{components}|{theme}|{assets}|{layout}|{content}'.encode()).hexdigest()
            self.assertEqual(Version._snapshot_digest(values),expected)

    def test_detail_and_planner_share_the_current_projection(self):
        f=fixture();transport=client(f)
        package=types.ModuleType('f05_adapters');package.__path__=[]
        rpc=types.ModuleType('f05_adapters.odoo_client');rpc.get_odoo_client=lambda:transport
        utils=types.ModuleType('utils');utils.__path__=[]
        with patch.dict(sys.modules,{'f05_adapters':package,'f05_adapters.odoo_client':rpc,
                                     'utils':utils,'utils.runtime_events':projection}):
            session=load('f05_adapters.session_adapter',ROOT/'nexora-console/backend/adapters/session_adapter.py')
            planner=load('f05_adapters.planner_adapter',ROOT/'nexora-console/backend/adapters/planner_adapter.py')
            detail=session.SessionAdapter().get_session(f.session.id)
            status=planner.PlannerAdapter().get_plan_status(str(f.session.id))
        self.assertEqual(detail['review'],status['review']);self.assertEqual(detail['activeVersionId'],status['activeVersionId'])


if __name__=='__main__':
    with patch.object(socket.socket,'connect',side_effect=AssertionError('No network')), \
         patch.object(subprocess,'Popen',side_effect=AssertionError('No subprocess')), \
         patch.object(threading.Thread,'start',side_effect=AssertionError('No threads')), \
         patch('odoo.modules.registry.Registry.new',side_effect=AssertionError('No database')):
        unittest.main()
