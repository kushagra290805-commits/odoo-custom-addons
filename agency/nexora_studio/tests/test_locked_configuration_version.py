"""Narrow F13 guard tests: actual AST-extracted owners, synthetic ORM only.

Run this file directly to avoid the historical Odoo test bootstrap. No Odoo
imports, registry, database, live configurations or lifecycle side effects.
Superclass write/copy/create and record assignment are intercepted; these
checks do not establish database transaction behavior.
"""
import ast
from copy import deepcopy
import logging
from pathlib import Path
from types import SimpleNamespace
import unittest

ADDON = Path(__file__).resolve().parents[1]


class ValidationError(Exception):
    pass


class InterceptedModel(list):
    def __init__(self, records=(), env=None):
        super().__init__(records)
        self.env = env
        self.super_writes = []

    def write(self, vals):
        self.super_writes.append(deepcopy(vals))
        for record in self:
            record.values.update(vals)
        return True


def definitions(relative, name, methods, base):
    """Execute actual owner method bodies with imports/field declarations omitted."""
    path = ADDON / relative
    tree = ast.parse(path.read_text(encoding='utf-8-sig'))
    owner = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == name)
    selected = [node for node in owner.body if isinstance(node, ast.FunctionDef) and node.name in methods]
    assert {node.name for node in selected} == set(methods)
    for method in selected:
        method.decorator_list = []
    owner = ast.ClassDef(name=name, bases=[ast.Name(id='Base', ctx=ast.Load())], keywords=[],
                         body=selected, decorator_list=[])
    namespace = {
        'Base': base, 'ValidationError': ValidationError, '_': lambda text: text,
        'uuid': SimpleNamespace(uuid4=lambda: 'SIMULATED-COPY-UUID'),
        '_logger': logging.getLogger('F13-SYNTHETIC'),
    }
    exec(compile(ast.fix_missing_locations(ast.Module(body=[owner], type_ignores=[])), str(path), 'exec'), namespace)
    return namespace[name]


Configuration = definitions('models/builder_configuration.py', 'BuilderConfiguration',
                            {'write', 'action_lock_configuration', 'action_archive_configuration'}, InterceptedModel)
Service = definitions('services/builder_configuration_service.py', 'BuilderConfigurationService',
                      {'create_configuration', 'clone_configuration', 'validate_configuration',
                       'lock_configuration', 'archive_configuration'}, object)


class SyntheticRecord:
    def __init__(self, identifier=101, **values):
        self.id = identifier
        self.values = dict(name='SIMULATED configuration', semantic_version='1.0.0',
                           configuration_uuid='SIMULATED-ORIGINAL-UUID', status='locked',
                           environment='development', git_history_sync_limit=50,
                           description='SIMULATED', notes='', active=True)
        self.values.update(values)
        self.copy_calls = []
        self.writes = []

    def __getattr__(self, name):
        return self.values[name]

    def __setattr__(self, name, value):
        # Model status assignments from actual lifecycle methods pass through
        # the actual write guard rather than mutating the fake record directly.
        if name in ('status',):
            self.write({name: value})
        else:
            object.__setattr__(self, name, value)

    def write(self, vals):
        records = Configuration([self])
        result = records.write(vals)
        self.writes.extend(records.super_writes)
        return result

    def exists(self):
        return True

    def copy(self, default):
        self.copy_calls.append(deepcopy(default))
        # Intercept native Odoo copy: new synthetic identity, no real create.
        return SyntheticRecord(identifier=201, **{**self.values, **default})


def service_for(record):
    service = Service()
    service.env = {'nexora.builder_configuration': SimpleNamespace(
        browse=lambda identifier: record if identifier == record.id else None)}
    return service


class LockedConfigurationVersionTests(unittest.TestCase):
    def assert_rejected_without_write(self, records, vals):
        owners = Configuration(records)
        before = [deepcopy(record.values) for record in records]
        supplied = deepcopy(vals)
        with self.assertRaisesRegex(ValidationError, 'immutable after creation'):
            owners.write(vals)
        self.assertEqual(owners.super_writes, [])
        self.assertEqual([record.values for record in records], before)
        self.assertEqual(vals, supplied)

    def test_audit_locked_invalid_version_rejected_before_super(self):
        self.assert_rejected_without_write([SyntheticRecord()], {'semantic_version': '1.0'})

    def test_locked_valid_different_version_also_rejected(self):
        self.assert_rejected_without_write([SyntheticRecord()], {'semantic_version': '2.0.0'})

    def test_archived_version_follows_existing_immutable_rule(self):
        self.assert_rejected_without_write([SyntheticRecord(status='archived')], {'semantic_version': '2.0.0'})

    def test_combined_metadata_write_rejected_without_partial_changes(self):
        self.assert_rejected_without_write([SyntheticRecord()], {
            'semantic_version': '2.0.0', 'notes': 'SIMULATED attempted note', 'active': False})

    def test_combined_status_transition_cannot_bypass_current_locked_guard(self):
        for state in ('draft', 'archived'):
            with self.subTest(state=state):
                self.assert_rejected_without_write([SyntheticRecord()], {
                    'status': state, 'semantic_version': '2.0.0'})

    def test_mixed_recordset_rejected_before_any_underlying_write(self):
        for states in (('draft', 'locked'), ('locked', 'draft'), ('draft', 'archived')):
            with self.subTest(states=states):
                records = [SyntheticRecord(identifier=101+i, status=state) for i, state in enumerate(states)]
                self.assert_rejected_without_write(records, {'semantic_version': '2.0.0', 'notes': 'SIMULATED'})

    def test_same_value_writes_follow_field_presence_convention(self):
        for state in ('locked', 'archived'):
            for field in ('name', 'semantic_version', 'environment', 'git_history_sync_limit'):
                with self.subTest(state=state, field=field):
                    record = SyntheticRecord(status=state)
                    self.assert_rejected_without_write([record], {field: record.values[field]})

    def test_existing_protected_fields_remain_protected(self):
        for field, value in [('name', 'SIMULATED changed'), ('environment', 'production'), ('git_history_sync_limit', 10)]:
            for state in ('locked', 'archived'):
                with self.subTest(field=field, state=state):
                    self.assert_rejected_without_write([SyntheticRecord(status=state)], {field: value})

    def test_draft_version_edits_and_batch_writes_remain_allowed(self):
        for version in ('2.0.0', '1.0'):
            with self.subTest(version=version):
                records = [SyntheticRecord(identifier=101+i, status='draft') for i in range(2)]
                owners = Configuration(records)
                self.assertIs(owners.write({'semantic_version': version}), True)
                self.assertEqual(owners.super_writes, [{'semantic_version': version}])
                self.assertTrue(all(record.semantic_version == version for record in records))
        # Draft editing does not replace the existing validation-at-lock boundary.

    def test_permitted_nonidentity_updates_remain_allowed(self):
        for state in ('draft', 'locked', 'archived'):
            with self.subTest(state=state):
                record = SyntheticRecord(status=state)
                values = {'description': 'SIMULATED revised description', 'notes': 'SIMULATED note', 'active': False}
                self.assertTrue(record.write(values))
                self.assertEqual(record.writes, [values])
                self.assertEqual(record.semantic_version, '1.0.0')

    def test_actual_clone_owner_copies_to_separate_editable_draft(self):
        original = SyntheticRecord()
        before = deepcopy(original.values)
        service = service_for(original)
        revised = service.clone_configuration(original.id)
        self.assertEqual(original.values, before)
        self.assertEqual(original.writes, [])
        self.assertEqual(len(original.copy_calls), 1)
        self.assertIsNot(revised, original)
        self.assertNotEqual(revised.id, original.id)
        self.assertNotEqual(revised.configuration_uuid, original.configuration_uuid)
        self.assertEqual((revised.status, revised.semantic_version), ('draft', '1.0.1'))
        self.assertTrue(revised.write({'semantic_version': '1.0.2'}))
        self.assertTrue(service_for(revised).lock_configuration(revised.id))
        self.assertEqual(revised.status, 'locked')
        self.assert_rejected_without_write([revised], {'semantic_version': '1.0.3'})
        self.assertEqual(original.values, before)

    def test_clone_existing_nonlocked_refusal_is_preserved(self):
        for state in ('draft', 'archived'):
            with self.subTest(state=state):
                record = SyntheticRecord(status=state)
                with self.assertRaisesRegex(ValidationError, 'Only locked configurations'):
                    service_for(record).clone_configuration(record.id)
                self.assertEqual(record.copy_calls, [])
                self.assertEqual(record.writes, [])

    def test_validation_and_model_lock_wrapper_remain_compatible(self):
        record = SyntheticRecord(status='draft', semantic_version='2.0.0')
        service = service_for(record)
        self.assertTrue(service.validate_configuration(record.id))
        owners = Configuration([record], env={'nexora.builder_configuration_service': service})
        owners.action_lock_configuration()
        self.assertEqual(record.status, 'locked')
        self.assertEqual(record.writes, [{'status': 'locked'}])
        self.assert_rejected_without_write([record], {'semantic_version': '2.0.1'})

    def test_invalid_draft_version_still_fails_existing_lock_validation(self):
        record = SyntheticRecord(status='draft', semantic_version='1.0')
        with self.assertRaisesRegex(ValidationError, 'X.Y.Z format'):
            service_for(record).lock_configuration(record.id)
        self.assertEqual(record.status, 'draft')
        self.assertEqual(record.writes, [])

    def test_archive_wrapper_keeps_version_and_protects_it_afterward(self):
        record = SyntheticRecord()
        owners = Configuration([record], env={'nexora.builder_configuration_service': service_for(record)})
        owners.action_archive_configuration()
        self.assertEqual(record.status, 'archived')
        self.assertEqual(record.semantic_version, '1.0.0')
        self.assertEqual(record.writes, [{'status': 'archived'}])
        self.assert_rejected_without_write([record], {'semantic_version': '2.0.0'})

    def test_create_owner_still_delegates_to_separate_creation_boundary(self):
        service = Service()
        creations = []
        result = object()
        service.env = {'nexora.builder_configuration': SimpleNamespace(
            create=lambda values: (creations.append(deepcopy(values)), result)[1])}
        values = {'name': 'SIMULATED new draft', 'semantic_version': '2.0.0', 'status': 'draft'}
        self.assertIs(service.create_configuration(values), result)
        self.assertEqual(creations, [values])


if __name__ == '__main__':
    unittest.main(verbosity=2)
