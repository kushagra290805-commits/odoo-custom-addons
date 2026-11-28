"""Actual service methods with mocked database/crypto boundaries; no inference."""
import sys, unittest, json
from types import SimpleNamespace as NS
from unittest.mock import MagicMock
sys.path.insert(0, 'D:/ODOO/community/odoo')
from odoo.tools import config
import odoo.modules.module as modules
config.parse_config(['-c', 'D:/ODOO/configs/dev.conf']); modules.initialize_sys_path()
from odoo.exceptions import AccessError, ValidationError
from odoo.addons.nexora_studio.services.client_environment_service import ClientEnvironmentService as Service

class LeadBinding(unittest.TestCase):
    def subject(self, owner=989, ready=True, leads=True, active=False):
        project=MagicMock(); project.id=989; project.lead_environment_id=NS(id=False)
        record=MagicMock(); record.id=44; record.project_id.id=owner
        record.status='ready' if ready else 'draft'
        record.client_api_token_active=active; record.client_api_token_hash='existing-hash' if active else False
        record.encrypted_client_api_token='encrypted-fixture'; record.db_name='isolated_fixture'
        project_model=MagicMock(); project_model.sudo().browse().exists.return_value=project
        env_model=MagicMock(); env_model.sudo().browse().exists.return_value=record
        registry=MagicMock(); registry._console_actor.return_value=NS(id=2)
        events=MagicMock()
        env=MagicMock(); env.__getitem__.side_effect=lambda name:{'nexora.project':project_model,'nexora.client_environment':env_model,'nexora.provider.registry':registry,'nexora.runtime_event':events}[name]
        subject=NS(env=env, _client_authorized_capabilities=lambda r:['leads'] if leads else [],
                   _client_module_installed=lambda *a:True,
                   issue_client_api_token=MagicMock(return_value={'token':'mock-plaintext-never-return','expires_at':'2027-01-01'}))
        return subject,project,record,registry,events

    def test_caller_is_checked_before_supplied_actor_or_sudo(self):
        s,p,r,registry,e=self.subject()
        registry._console_actor.side_effect=AccessError('Caller denied')
        with self.assertRaises(AccessError):Service.configure_project_lead_environment(s,989,44,2)
        p.write.assert_not_called();s.issue_client_api_token.assert_not_called()

    def test_cross_project_not_ready_and_no_capability_denied(self):
        for kw,exc in [({'owner':986},AccessError),({'ready':False},ValidationError),({'leads':False},ValidationError)]:
            s,p,r,registry,e=self.subject(**kw)
            with self.assertRaises(exc):Service.configure_project_lead_environment(s,989,44,2)
            s.issue_client_api_token.assert_not_called()

    def test_bind_never_issues_and_audit_has_no_credential(self):
        s,p,r,registry,e=self.subject()
        result=Service.configure_project_lead_environment(s,989,44,2)
        self.assertEqual(result,{'operation':'lead_environment_bound'})
        s.issue_client_api_token.assert_not_called()
        self.assertNotIn('plaintext',str(e.sudo().create.call_args))

    def test_initial_issue_refuses_existing_credential(self):
        s,p,r,registry,e=self.subject(active=True)
        with self.assertRaises(ValidationError):Service.configure_project_lead_environment(s,989,44,2,'issue')
        s.issue_client_api_token.assert_not_called()

    def test_initial_issue_returns_only_metadata(self):
        s,p,r,registry,e=self.subject()
        result=Service.configure_project_lead_environment(s,989,44,2,'issue')
        self.assertEqual(set(result),{'operation','expires_at'})
        self.assertNotIn('mock-plaintext',json.dumps(result))
        self.assertIn('FOR UPDATE',s.env.cr.execute.call_args.args[0])

    def test_resolver_is_private(self):
        self.assertFalse(hasattr(Service,'get_project_lead_runtime_token'))
        self.assertTrue(callable(Service._get_project_lead_runtime_token))

if __name__=='__main__':unittest.main()
