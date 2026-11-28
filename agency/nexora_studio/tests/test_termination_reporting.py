"""F15 offline method owners with synthetic ORM, filesystem and transport only."""
import ast
from contextlib import contextmanager, ExitStack
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch
import json
from typing import Any, Dict

ROOT = Path(__file__).resolve().parents[4]
ADDON = ROOT / 'custom-addons/agency/nexora_studio'
SENTINEL = 'PRIVATE-path-token-exception'


def method(path, owner, name, namespace=None):
    tree = ast.parse(path.read_text(encoding='utf-8'))
    parent = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == owner)
    node = next(n for n in parent.body if isinstance(n, ast.FunctionDef) and n.name == name)
    node.decorator_list = []
    scope = dict(namespace or {})
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), 'exec'), scope)
    return scope[name]


def fixture(fault=None, workspace=True, absent=False):
    operations = []
    record = NS(id=41, status='running', closed_at=None)
    ws = NS(workspace_slug='SIMULATED', workspace_uuid='SIMULATED')
    def unlink():
        operations.append('unlink')
        if fault == 'unlink': raise RuntimeError(SENTINEL)
    ws.unlink = unlink
    record.workspace_id = ws if workspace else False
    def write(values):
        operations.append('clear_relation')
        for k, v in values.items(): setattr(record, k, v)
    record.write = write
    @contextmanager
    def savepoint():
        previous = record.workspace_id
        operations.append('savepoint')
        try: yield
        except Exception:
            record.workspace_id = previous
            operations.append('rollback')
            raise
    def rmtree(path):
        operations.append('rmtree')
        if fault == 'partial': raise OSError(SENTINEL)
    class FakePath:
        def __truediv__(self, slug): return self
        def exists(self): return not absent
    workspace_service = NS(_get_workspace_root=lambda: FakePath())
    delete_owner = method(ADDON/'services/workspace_service.py', 'WorkspaceService', 'delete_workspace',
                          {'shutil': NS(rmtree=rmtree), '_logger': Mock(), 'ValidationError': RuntimeError,
                           '_': lambda value: value})
    def delete(workspace):
        operations.append('delete')
        return delete_owner(workspace_service, workspace)
    service = NS(env={'nexora.workspace_service': NS(delete_workspace=delete)})
    class Env(dict): pass
    service.env = Env(service.env)
    service.env.cr = NS(savepoint=savepoint)
    service.stop_session = lambda session: operations.append('stop')
    service._emit_event = lambda session, event, message: operations.append(('event', event, message))
    fn = method(ADDON/'services/builder_session_service.py', 'BuilderSessionService', 'destroy_session',
                {'fields': NS(Datetime=NS(now=lambda: 'SIMULATED-TIME')),
                 'RuntimeEvents': NS(SESSION_DESTROYED='session.destroyed'), '_logger': Mock()})
    normalize = method(ADDON/'services/builder_session_service.py', 'BuilderSessionService', 'normalize_destroy_report')
    service.normalize_destroy_report = lambda sid, result: normalize(service, sid, result)
    service.destroy_session = lambda session, **kw: fn(service, session, **kw)
    return lambda **kw: fn(service, record, **kw), record, operations, service


def setUpModule():
    global safety
    safety = ExitStack()
    for target in ('shutil.rmtree', 'os.remove', 'os.unlink', 'os.kill', 'subprocess.Popen',
                   'subprocess.run', 'socket.socket.connect', 'socket.socket.bind', 'threading.Thread.start'):
        safety.enter_context(patch(target, side_effect=AssertionError('Live boundary forbidden')))


def tearDownModule():
    safety.close()


def result(cleanup='completed', sid=41):
    return dict(session_id=sid, cancelled=True, cleanup=cleanup,
                reason={'completed': 'cleanup_completed', 'not_required': 'no_workspace', 'failed': 'cleanup_failed'}[cleanup])


def model_action(records, service, report_cleanup=False):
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
    fn = method(ADDON/'models/builder_session.py', 'BuilderSession', 'action_destroy_session')
    return fn(collection, report_cleanup=report_cleanup)


def adapter(client):
    path = ROOT/'nexora-console/backend/adapters/session_adapter.py'
    scope = {'Any': Any, 'Dict': Dict, 'get_odoo_client': lambda: client}
    normalize = method(path, 'SessionAdapter', 'normalize_destroy_report', scope)
    owner = NS(MODEL='nexora.builder_session', normalize_destroy_report=normalize)
    terminate = method(path, 'SessionAdapter', 'action_terminate', scope)
    owner.action_terminate = lambda sid: terminate(owner, sid)
    return owner


def bff(owner, sid=41, authorized=True):
    events = []
    class HTTPError(Exception):
        def __init__(self, status_code, detail): self.status_code, self.detail = status_code, detail
    def access(sid, user):
        if not authorized: raise PermissionError('SIMULATED-denied')
    scope = {'Depends': lambda value: None, 'require_console_staff': None,
             '_require_session_access': access, 'session_adapter': owner,
             '_emit_event': lambda *args: events.append(args), 'HTTPException': HTTPError}
    path = ROOT/'nexora-console/backend/api/routes.py'
    node = next(n for n in ast.parse(path.read_text(encoding='utf-8')).body
                if isinstance(n, ast.FunctionDef) and n.name == 'terminate_session')
    node.decorator_list = []
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), 'exec'), scope)
    return scope['terminate_session'](sid, {}), events


class TerminationReportingTests(unittest.TestCase):
    def test_existing_cleanup_exception_must_not_report_literal_success(self):
        run, record, operations, _ = fixture('partial')
        self.assertIs(run(), False, 'caught partial deletion must not report literal True')
        self.assertEqual(record.status, 'cancelled')
        self.assertEqual(operations.count('stop'), 1)
        self.assertEqual(operations.count('delete'), 1)

    def test_real_service_and_workspace_owners_preserve_operations_and_safe_event(self):
        for fault, workspace, absent, cleanup in ((None, True, False, 'completed'),
                (None, False, False, 'not_required'), (None, True, True, 'completed'),
                ('partial', True, False, 'failed'), ('unlink', True, False, 'failed')):
            with self.subTest(fault=fault, workspace=workspace, absent=absent):
                run, record, ops, _ = fixture(fault, workspace, absent)
                value = run(report_cleanup=True)
                self.assertEqual(value, result(cleanup))
                expected = ['stop']
                if workspace:
                    expected += ['savepoint', 'clear_relation', 'delete']
                    if not absent: expected += ['rmtree']
                    if fault != 'partial': expected += ['unlink']
                    if fault: expected += ['rollback']
                self.assertEqual(ops[:-1], expected)
                self.assertEqual(ops[-1][:2], ('event', 'session.destroyed'))
                self.assertIn('Runtime stop is not verified', ops[-1][2])
                self.assertNotIn(SENTINEL, json.dumps([value, ops[-1]]))
                self.assertEqual(record.status, 'cancelled')
                self.assertEqual(record.closed_at, 'SIMULATED-TIME')
                self.assertEqual(bool(record.workspace_id), bool(workspace and fault))
                legacy, _, _, _ = fixture(fault, workspace, absent)
                self.assertIs(legacy(), cleanup != 'failed')

    def test_form_mixed_results_one_warning_singleton_before_effects_and_success_return(self):
        service = NS(destroy_session=Mock(side_effect=[result(), result('failed', 42)]))
        normalize = method(ADDON/'services/builder_session_service.py', 'BuilderSessionService', 'normalize_destroy_report')
        service.normalize_destroy_report = lambda sid, value: normalize(service, sid, value)
        records = [NS(id=41), NS(id=42)]
        warning = model_action(records, service)
        self.assertEqual(service.destroy_session.call_count, 2)
        self.assertEqual([c.args[0].id for c in service.destroy_session.call_args_list], [41, 42])
        self.assertEqual(warning['type'], 'ir.actions.client')
        self.assertEqual(warning['tag'], 'display_notification')
        self.assertEqual(warning['params']['type'], 'warning')
        self.assertNotIn(SENTINEL, json.dumps(warning))
        service.destroy_session.reset_mock(side_effect=True)
        with self.assertRaises(ValueError): model_action(records, service, True)
        service.destroy_session.assert_not_called()
        service.destroy_session.return_value = result()
        self.assertIsNone(model_action(records[:1], service))
        service.destroy_session.return_value = True
        self.assertEqual(model_action(records[:1], service)['params']['type'], 'warning')

    def test_structured_service_model_rpc_adapter_bff_http_roundtrip(self):
        for fault, workspace, absent, cleanup in ((None, True, False, 'completed'),
                (None, False, False, 'not_required'), (None, True, True, 'completed'),
                ('partial', True, False, 'failed'), ('unlink', True, False, 'failed')):
            with self.subTest(fault=fault, workspace=workspace, absent=absent):
                _, record, ops, service = fixture(fault, workspace, absent)
                def call(model, action, args, kwargs):
                    self.assertEqual((model, action, args, kwargs),
                        ('nexora.builder_session', 'action_destroy_session', [[41]], {'report_cleanup': True}))
                    return json.loads(json.dumps(model_action([record], service, **kwargs)))
                client = NS(call=Mock(side_effect=call))
                value, events = bff(adapter(client))
                value = json.loads(json.dumps(value))
                self.assertEqual(value, dict(status='partial' if fault else 'success', action='terminate', **result(cleanup)))
                self.assertEqual(events, [('session', 41, 'SESSION_UPDATED')])
                self.assertEqual(client.call.call_count, 1)
                self.assertEqual(ops.count('stop'), 1)
                self.assertEqual(ops.count('delete'), int(workspace))
                self.assertNotIn(SENTINEL, json.dumps(value))

    def test_unknown_invalid_legacy_mismatch_no_fallback_or_payload_leak(self):
        values = [None, True, False, {}, [], SENTINEL, result(sid=42),
                  {**result(), 'session_id': True}, {**result(), 'cancelled': 'true'},
                  {**result(), 'cleanup': []}, {**result(), 'reason': SENTINEL}]
        for value in values:
            with self.subTest(value=type(value).__name__):
                client = NS(call=Mock(return_value=value))
                report, events = bff(adapter(client))
                self.assertEqual(report, dict(status='unverified', action='terminate', session_id=41,
                                             cancelled=None, cleanup='unverified', reason='outcome_unverified'))
                self.assertEqual(client.call.call_count, 1)
                self.assertEqual(len(events), 1)
                self.assertNotIn(SENTINEL, json.dumps(report))
                normalize = method(ADDON/'services/builder_session_service.py', 'BuilderSessionService', 'normalize_destroy_report')
                self.assertEqual(normalize(None, 41, value),
                                 {k: report[k] for k in ('session_id', 'cancelled', 'cleanup', 'reason')})
        client = NS(call=Mock(return_value={**result(), 'secret': SENTINEL}))
        self.assertNotIn(SENTINEL, json.dumps(bff(adapter(client))[0]))

    def test_cleanup_alone_does_not_verify_cancellation(self):
        client = NS(call=Mock(return_value={**result(), 'cancelled': False}))
        report, _ = bff(adapter(client))
        self.assertEqual(report['status'], 'unverified')
        self.assertIs(report['cancelled'], False)
        self.assertEqual(client.call.call_count, 1)

    def test_authorization_and_transport_errors_keep_existing_path_no_resend(self):
        client = NS(call=Mock(side_effect=RuntimeError('SIMULATED transport failure')))
        with self.assertRaises(Exception) as caught: bff(adapter(client))
        self.assertEqual(caught.exception.status_code, 500)
        self.assertEqual(client.call.call_count, 1)
        client.call.reset_mock()
        with self.assertRaises(PermissionError): bff(adapter(client), authorized=False)
        client.call.assert_not_called()

    def test_direct_controller_existing_envelope_and_service_path(self):
        for fault, cleanup in ((None, 'completed'), ('partial', 'failed')):
            _, record, ops, service = fixture(fault)
            request = NS(env={'nexora.builder_session': NS(search=Mock(return_value=record)),
                              'nexora.builder_session_service': service})
            controller = NS(_check_auth=lambda: True, _success_response=lambda data: {'data': data},
                            _error_response=lambda status, message: {'error': message, 'status': status})
            fn = method(ADDON/'controllers/builder_session_api.py', 'BuilderSessionAPI', 'destroy_session',
                        {'request': request})
            value = fn(controller, 'SIMULATED-UUID')
            self.assertEqual(value, {'data': dict(status='partial' if fault else 'success', action='terminate', **result(cleanup))})
            self.assertEqual(ops.count('stop'), 1)
            self.assertEqual(ops.count('delete'), 1)
            self.assertNotIn(SENTINEL, json.dumps(value))
            for response in (True, None, {}, result(sid=42)):
                service.destroy_session = Mock(return_value=response)
                unknown = fn(controller, 'SIMULATED-UUID')
                self.assertEqual(unknown['data']['status'], 'unverified')
                self.assertEqual(unknown['data']['cleanup'], 'unverified')
                self.assertEqual(service.destroy_session.call_count, 1)


if __name__ == '__main__':
    unittest.main(verbosity=2)
