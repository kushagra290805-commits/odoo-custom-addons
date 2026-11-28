"""F08: actual method definitions, fake runtime/ORM/savepoint/transport only."""
import ast
from contextlib import contextmanager, ExitStack
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch
from typing import Any, Dict
import json
import sys

ROOT = Path(__file__).resolve().parents[4]
ADDON = ROOT / 'custom-addons/agency/nexora_studio'
SENTINEL = 'SIMULATED-PRIVATE-EXCEPTION'
PREIMAGE = None
if '--preimage' in sys.argv:
    index = sys.argv.index('--preimage')
    PREIMAGE = Path(sys.argv[index + 1])
    del sys.argv[index:index + 2]


def method(path, owner, name, namespace=None):
    parent = next(n for n in ast.parse(path.read_text(encoding='utf-8')).body
                  if isinstance(n, ast.ClassDef) and n.name == owner)
    node = next(n for n in parent.body if isinstance(n, ast.FunctionDef) and n.name == name)
    node.decorator_list = []
    scope = dict(namespace or {})
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), 'exec'), scope)
    return scope[name]


def fixture(error=False, mode='normal', owner_result=None, source=None):
    trace = []
    class Record:
        def __init__(self, label, **values):
            object.__setattr__(self, '_label', label)
            for key, value in values.items(): object.__setattr__(self, key, value)
        def __setattr__(self, key, value):
            trace.append(('write', self._label, key, value))
            object.__setattr__(self, key, value)
    session = Record('session', id=41, runtime_state='stopped' if mode == 'inactive' else 'running', session_uuid='SIMULATED')
    runtimes = [Record('git', id=2, runtime_type='git', status='running', process_id=234),
                Record('preview', id=1, runtime_type='preview', status='running', process_id=123)]
    if mode == 'skipped':
        for record in runtimes:
            object.__setattr__(record, 'status', 'stopped')
            object.__setattr__(record, 'process_id', 0)
    if mode == 'empty': runtimes = []
    @contextmanager
    def savepoint():
        trace.append('savepoint')
        try: yield
        except Exception:
            trace.append('rollback')
            raise
        else: trace.append('release')
    def dispatch(record, action):
        trace.append(('dispatch', record.id, action))
        if error and record.id == 1: raise RuntimeError(SENTINEL)
        return owner_result
    def search(domain):
        trace.append(('search', domain))
        return runtimes
    def order():
        trace.append('order')
        return ['git', 'preview']
    class Env(dict): pass
    env = Env({'nexora.runtime_service': NS(build_dependency_graph=order, _dispatch_runtime=dispatch),
               'nexora.runtime': NS(search=search)})
    env.cr = NS(savepoint=savepoint)
    service = NS(env=env, _emit_event=lambda *a, **kw: trace.append(('event', a[1], a[2])))
    logger = NS(info=lambda *args: trace.append(('log_info', args)),
                error=lambda *args: trace.append(('log_error', args[:2], str(args[2]))))
    namespace = {'fields': NS(Datetime=NS(now=lambda: 'SIMULATED-TIME')), '_logger': logger,
                 'RuntimeEvents': NS(SESSION_STATE_CHANGED='state', RUNTIME_STOPPED='stopped', RUNTIME_CRASHED='crashed')}
    path = ADDON/'services/builder_session_service.py'
    fn = method(source or path, 'BuilderSessionService', 'stop_session', namespace)
    normalize = method(path, 'BuilderSessionService', 'normalize_stop_report')
    service.normalize_stop_report = lambda sid, value: normalize(service, sid, value)
    service.stop_session = lambda record, **kw: fn(service, record, **kw)
    return lambda **kw: fn(service, session, **kw), trace, service, session


def report(status='unverified', sid=41):
    return dict(session_id=sid, action='pause', status=status, runtime_state='unverified',
                reason='stop_path_error' if status == 'failed' else 'stop_unverified')


def model(records, service, report_stop=False):
    class Records(list):
        def ensure_one(self):
            if len(self) != 1: raise ValueError('singleton required')
        @property
        def id(self): return self[0].id
        def __getattr__(self, key): return getattr(self[0], key)
        def __setattr__(self, key, value):
            if key == 'env': object.__setattr__(self, key, value)
            else: setattr(self[0], key, value)
    collection = Records(records)
    collection.env = {'nexora.builder_session_service': service}
    fn = method(ADDON/'models/builder_session.py', 'BuilderSession', 'action_stop_runtime')
    return fn(collection, report_stop=report_stop)


def adapter(client):
    path = ROOT/'nexora-console/backend/adapters/session_adapter.py'
    scope = {'Any': Any, 'Dict': Dict, 'get_odoo_client': lambda: client}
    owner = NS(MODEL='nexora.builder_session')
    owner.normalize_stop_report = method(path, 'SessionAdapter', 'normalize_stop_report', scope)
    fn = method(path, 'SessionAdapter', 'action_stop', scope)
    owner.action_stop = lambda sid: fn(owner, sid)
    return owner


class HTTPError(Exception):
    def __init__(self, status_code, detail): self.status_code, self.detail = status_code, detail


def bff(owner, trace, authorized=True):
    def access(sid, user):
        trace.append(('access', sid))
        if not authorized: raise PermissionError('SIMULATED-denied')
    scope = {'Depends': lambda value: None, 'require_console_staff': None,
             '_require_session_access': access, 'session_adapter': owner,
             '_emit_event': lambda *args: trace.append(('update', *args)), 'HTTPException': HTTPError}
    path = ROOT/'nexora-console/backend/api/routes.py'
    node = next(n for n in ast.parse(path.read_text(encoding='utf-8')).body
                if isinstance(n, ast.FunctionDef) and n.name == 'pause_session')
    node.decorator_list = []
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), 'exec'), scope)
    return scope['pause_session'](41, {})


def setUpModule():
    global safety
    safety = ExitStack()
    for target in ('shutil.rmtree', 'os.remove', 'os.unlink', 'os.kill', 'subprocess.Popen',
                   'subprocess.run', 'socket.socket.connect', 'socket.socket.bind', 'threading.Thread.start'):
        safety.enter_context(patch(target, side_effect=AssertionError('Live boundary forbidden')))


def tearDownModule():
    safety.close()


class StopReportingTests(unittest.TestCase):
    def test_observed_error_report_does_not_claim_stopped_and_legacy_is_unchanged(self):
        run, trace, _, _ = fixture(error=True)
        self.assertEqual(run(report_stop=True), report('failed'))
        self.assertEqual([x[1] for x in trace if isinstance(x, tuple) and x[0] == 'dispatch'], [1, 2])
        self.assertEqual(trace.count('rollback'), 1)
        legacy, legacy_trace, _, _ = fixture(error=True)
        self.assertEqual(legacy(), 'Session stopped successfully.')
        self.assertEqual(trace, legacy_trace)

    def test_normal_inactive_skipped_empty_and_claimed_owner_success_are_unverified(self):
        for mode in ('normal', 'inactive', 'skipped', 'empty'):
            for value in (None, True, False, 'stopped', {'status': 'stopped'}, report('failed')):
                with self.subTest(mode=mode, value=value):
                    run, trace, _, _ = fixture(mode=mode, owner_result=value)
                    self.assertEqual(run(report_stop=True), report())
                    legacy, oldtrace, _, _ = fixture(mode=mode, owner_result=value)
                    self.assertEqual(legacy(), 'Session is not currently active.' if mode == 'inactive' else 'Session stopped successfully.')
                    self.assertEqual(trace, oldtrace)
                    self.assertEqual(sum(isinstance(x, tuple) and x[0] == 'dispatch' for x in trace), 2 if mode == 'normal' else 0)

    @unittest.skipUnless(PREIMAGE, 'Pass --preimage to compare exact pre-edit operation traces')
    def test_exact_preimage_dispatch_skip_write_savepoint_event_log_traces(self):
        for mode in ('normal', 'inactive', 'skipped', 'empty'):
            for error in (False, True):
                with self.subTest(mode=mode, error=error):
                    old, oldtrace, _, _ = fixture(error=error, mode=mode, source=PREIMAGE)
                    current, trace, _, _ = fixture(error=error, mode=mode)
                    old(); current(report_stop=True)
                    self.assertEqual(oldtrace, trace)

    def test_failure_is_local_to_this_invocation_not_record_metadata(self):
        run, _, service, session = fixture(error=True)
        self.assertEqual(run(report_stop=True)['status'], 'failed')
        session.runtime_state = 'running'
        service.env['nexora.runtime_service']._dispatch_runtime = Mock(return_value=report('failed'))
        self.assertEqual(run(report_stop=True), report())

    def test_model_rpc_adapter_bff_serialization_exact_target_and_one_call(self):
        for error in (False, True):
            _, _, service, session = fixture(error=error)
            transport_trace = []
            def call(owner, action, args, kwargs):
                self.assertEqual((owner, action, args, kwargs),
                    ('nexora.builder_session', 'action_stop_runtime', [[41]], {'report_stop': True}))
                transport_trace.append(('rpc', 41))
                return json.loads(json.dumps(model([session], service, **kwargs)))
            client = NS(call=Mock(side_effect=call))
            actual = json.loads(json.dumps(bff(adapter(client), transport_trace)))
            self.assertEqual(actual, report('failed' if error else 'unverified'))
            self.assertNotIn(SENTINEL, json.dumps(actual))
            self.assertEqual(client.call.call_count, 1)
            self.assertEqual(transport_trace, [('access', 41), ('rpc', 41), ('update', 'session', 41, 'SESSION_UPDATED')])

    def test_model_default_loops_once_and_opt_in_requires_singleton_before_effects(self):
        _, _, service, session = fixture()
        service.stop_session = Mock(return_value='Session stopped successfully.')
        records = [session, NS(id=42)]
        self.assertIsNone(model(records, service))
        self.assertEqual([x.args[0].id for x in service.stop_session.call_args_list], [41, 42])
        self.assertTrue(all(not x.kwargs for x in service.stop_session.call_args_list))
        service.stop_session.reset_mock()
        with self.assertRaises(ValueError): model(records, service, True)
        service.stop_session.assert_not_called()

    def test_invalid_legacy_wrong_identity_action_and_claimed_stopped_are_unknown(self):
        values = [None, True, False, [], {}, SENTINEL, report('failed', 42),
                  {**report('failed'), 'session_id': True}, {**report('failed'), 'action': 'terminate'},
                  {**report('failed'), 'status': 'stopped'}, {**report('failed'), 'status': 'success'},
                  {**report('failed'), 'runtime_state': 'stopped'}, {**report('failed'), 'reason': SENTINEL},
                  {**report('failed'), 'status': []}]
        _, _, service, session = fixture()
        for value in values:
            with self.subTest(value=value):
                self.assertEqual(service.normalize_stop_report(41, value), report())
                service.stop_session = Mock(return_value=value)
                self.assertEqual(model([session], service, True), report())
                client = NS(call=Mock(return_value=value))
                self.assertEqual(bff(adapter(client), []), report())
                self.assertEqual(client.call.call_count, 1)
        client = NS(call=Mock(return_value={**report('failed'), 'raw': SENTINEL}))
        self.assertEqual(bff(adapter(client), []), report('failed'))

    def test_access_and_transport_error_paths_do_not_retry_or_emit_updates(self):
        client = NS(call=Mock(side_effect=RuntimeError('SIMULATED unavailable')))
        trace = []
        with self.assertRaises(HTTPError) as error: bff(adapter(client), trace)
        self.assertEqual(error.exception.status_code, 500)
        self.assertEqual(client.call.call_count, 1)
        self.assertEqual(trace, [('access', 41)])
        client.call.reset_mock()
        with self.assertRaises(PermissionError): bff(adapter(client), [], authorized=False)
        client.call.assert_not_called()

    def test_direct_controller_auth_lookup_envelope_and_outcomes(self):
        for error in (False, True):
            _, _, service, session = fixture(error=error)
            lookup = Mock(return_value=session)
            request = NS(env={'nexora.builder_session': NS(search=lookup), 'nexora.builder_session_service': service},
                         make_response=lambda data, headers, status: (status, json.loads(data)))
            path = ADDON/'controllers/builder_session_api.py'
            controller = NS(_check_auth=lambda: True)
            for name in ('_success_response', '_error_response'):
                fn = method(path, 'BuilderSessionAPI', name, {'request': request, 'json': json})
                setattr(controller, name, lambda *args, _fn=fn: _fn(controller, *args))
            fn = method(path, 'BuilderSessionAPI', 'stop_session', {'request': request})
            status, value = fn(controller, 'SIMULATED-UUID')
            self.assertEqual(status, 200)
            message = value['data'].pop('message')
            self.assertIn('Runtime state is unverified', message)
            self.assertEqual(value, {'data': report('failed' if error else 'unverified')})
            lookup.assert_called_once_with([('session_uuid', '=', 'SIMULATED-UUID')], limit=1)
            controller._check_auth = lambda: False
            self.assertEqual(fn(controller, 'SIMULATED-UUID')[0], 403)
            self.assertEqual(lookup.call_count, 1)
            controller._check_auth = lambda: True
            lookup.return_value = None
            self.assertEqual(fn(controller, 'SIMULATED-UUID')[0], 404)


if __name__ == '__main__':
    unittest.main(verbosity=2)
