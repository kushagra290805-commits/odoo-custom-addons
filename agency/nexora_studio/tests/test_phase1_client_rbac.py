# -*- coding: utf-8 -*-
"""Phase 1 — Client RBAC and Console Security Boundary Tests.

Verifies:
  1. Each authorized staff role (super_admin, admin, developer) passes require_console_staff.
  2. A client token receives 403 on console-only endpoints.
  3. Anonymous and invalid/expired-token requests receive 401 on protected endpoints.
  4. A client cannot access AI operations, provider config, session management, or environment administration.
  5. A client with a missing or invalid partner identity cannot pass require_client_user.
  6. A valid client role with a verified partner identity passes require_client_user.
  7. Role resolution behaves correctly for users with multiple security groups (staff precedence).
  8. Existing staff login and authorized staff API access remain functional.
  9. Existing generated-client authentication and /api/v1/client/* behavior remain unchanged.
  10. Permission isolation: client group never receives console or admin permissions.

Run with:
    python custom-addons/agency/nexora_studio/tests/test_phase1_client_rbac.py
"""
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

BACKEND = r'D:\ODOO\nexora-console\backend'
ADDON = r'D:\ODOO\custom-addons\agency\nexora_studio'
sys.path.insert(0, BACKEND)

os.environ.setdefault('DEBUG', 'true')
os.environ.setdefault('JWT_SECRET', 'phase1-rbac-test-secret-at-least-32-chars-long')
os.environ.setdefault('ODOO_USERNAME', 'test')
os.environ.setdefault('ODOO_PASSWORD', 'test')

# Isolate the OdooClient singleton before importing the app modules.
from adapters import odoo_client as odoo_client_mod  # noqa: E402
odoo_client_mod._client_instance = MagicMock()
odoo_client_mod._client_instance.is_connected.return_value = True

import xmlrpc.client  # noqa: E402


class _FakeServerProxy:
    def __init__(self, *a, **k):
        pass

    def authenticate(self, db, login, password, ctx):
        if (login, password) == ('admin', 'secret'):
            return 2
        if (login, password) == ('client_user', 'client_secret'):
            return 10
        if (login, password) == ('client_no_partner', 'client_secret'):
            return 11
        return False

    def execute_kw(self, db, uid, password, model, method, args=None, kwargs=None):
        if model == 'res.users' and method == 'get_nexora_role':
            if uid == 2:
                return 'admin'
            if uid in (10, 11):
                return 'client'
            return 'none'
        if model == 'res.users' and method == 'read':
            if uid == 10:
                return [{'id': 10, 'partner_id': [42, 'Acme Client Corp']}]
            if uid == 11:
                return [{'id': 11, 'partner_id': False}]
            return [{'id': uid, 'partner_id': False}]
        return True


_auth_patch = patch.object(xmlrpc.client, 'ServerProxy', _FakeServerProxy, create=True)

import main as bff_main  # noqa: E402
from api import routes as bff_routes  # noqa: E402
from security.auth import (  # noqa: E402
    create_access_token,
    require_console_staff,
    require_client_user,
    STAFF_ROLES,
)
from fastapi import HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import importlib.util

# Minimal sys.modules stubs so we can import without a full Odoo environment
for mod in ["odoo", "odoo.exceptions", "odoo.fields"]:
    if mod not in sys.modules:
        sys.modules[mod] = MagicMock()


def _load_direct(module_name: str, filepath: str):
    spec = importlib.util.spec_from_file_location(module_name, filepath)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = mod
    spec.loader.exec_module(mod)
    return mod


_ps_mod = _load_direct("nx_permission_service", os.path.join(ADDON, "services", "permission_service.py"))
PermissionService = _ps_mod.PermissionService
_GROUP_PERMISSION_MAP = _ps_mod._GROUP_PERMISSION_MAP

_pr_mod = _load_direct("nx_permission_registry", os.path.join(ADDON, "security", "permission_registry.py"))
get_user_primary_role = _pr_mod.get_user_primary_role
get_user_permissions = _pr_mod.get_user_permissions
NEXORA_PERMISSIONS = _pr_mod.NEXORA_PERMISSIONS


def _make_mock_user(**groups):
    user = MagicMock()
    user.id = 100

    def has_group(xml_id):
        return groups.get(xml_id, False)

    user.has_group.side_effect = has_group
    return user


class TestPhase1ClientRBAC(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls._auth = _auth_patch
        cls._auth.start()
        cls.client = TestClient(bff_main.app)

        cls.super_admin_token = create_access_token({'sub': 'super', 'uid': 1, 'role': 'super_admin'})
        cls.admin_token = create_access_token({'sub': 'admin', 'uid': 2, 'role': 'admin'})
        cls.developer_token = create_access_token({'sub': 'dev', 'uid': 3, 'role': 'developer'})
        cls.viewer_token = create_access_token({'sub': 'view', 'uid': 4, 'role': 'viewer'})
        cls.valid_client_token = create_access_token({'sub': 'client', 'uid': 10, 'role': 'client', 'partner_id': 42})
        cls.client_no_partner_token = create_access_token({'sub': 'client_nopid', 'uid': 11, 'role': 'client'})
        cls.client_zero_partner_token = create_access_token({'sub': 'client_zeropid', 'uid': 12, 'role': 'client', 'partner_id': 0})
        cls.client_bool_partner_token = create_access_token({'sub': 'client_boolpid', 'uid': 13, 'role': 'client', 'partner_id': True})

    @classmethod
    def tearDownClass(cls):
        cls._auth.stop()

    def _auth_header(self, token: str):
        return {'Authorization': f'Bearer {token}'}

    # ── Test 1: Each authorized staff role passes require_console_staff ──────
    def test_01_staff_roles_pass_guard(self):
        for role in ['super_admin', 'admin', 'developer']:
            payload = {'sub': 'staff', 'uid': 99, 'role': role}
            res = require_console_staff(payload)
            self.assertEqual(res, payload, f"Expected {role} to pass require_console_staff")

    # ── Test 2: A client token receives 403 on console-only endpoints ────────
    def test_02_client_token_receives_403_on_console_endpoints(self):
        console_endpoints = [
            ('/api/v1/projects', 'GET'),
            ('/api/v1/projects', 'POST'),
            ('/api/v1/sessions', 'GET'),
            ('/api/v1/sessions', 'POST'),
            ('/api/v1/dashboard', 'GET'),
            ('/api/v1/dashboard/health', 'GET'),
            ('/api/v1/config/odoo-settings-url', 'GET'),
            ('/api/v1/templates', 'GET'),
            ('/api/v1/builder-configurations', 'GET'),
        ]
        headers = self._auth_header(self.valid_client_token)
        for path, method in console_endpoints:
            if method == 'GET':
                res = self.client.get(path, headers=headers)
            else:
                res = self.client.post(path, json={}, headers=headers)
            self.assertEqual(
                res.status_code, 403,
                f"Expected 403 for client on {method} {path}, got {res.status_code}: {res.text}"
            )
            self.assertEqual(res.json().get('detail'), "Agency staff access required")

    # ── Test 3: Anonymous and invalid/expired requests cannot access endpoints ─
    def test_03_anonymous_and_invalid_tokens_rejected(self):
        # Anonymous request -> 401
        res = self.client.get('/api/v1/projects')
        self.assertEqual(res.status_code, 401)

        # Bogus token -> 401
        res = self.client.get('/api/v1/projects', headers={'Authorization': 'Bearer invalid.token.value'})
        self.assertEqual(res.status_code, 401)

        # Expired token -> 401
        import jwt
        from datetime import datetime, timedelta
        from config.settings import settings
        expired_payload = {
            'sub': 'admin', 'uid': 2, 'role': 'admin',
            'exp': datetime.utcnow() - timedelta(minutes=10)
        }
        expired_token = jwt.encode(expired_payload, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM)
        res = self.client.get('/api/v1/projects', headers=self._auth_header(expired_token))
        self.assertEqual(res.status_code, 401)

    # ── Test 4: Client cannot access AI, providers, sessions, environments ───
    def test_04_client_cannot_access_privileged_subsystems(self):
        privileged_paths = [
            ('/api/v1/ai/jobs/running', 'GET'),
            ('/api/v1/ai/queue', 'GET'),
            ('/api/v1/ai/metrics/dashboard', 'GET'),
            ('/api/v1/ai/tokens', 'GET'),
            ('/api/v1/providers', 'GET'),
            ('/api/v1/providers/p1', 'GET'),
            ('/api/v1/providers/p1/test', 'POST'),
            ('/api/v1/projects/1/environments', 'GET'),
            ('/api/v1/projects/1/capabilities', 'GET'),
            ('/api/v1/client-environments/1', 'GET'),
            ('/api/v1/client-environments/1/provision', 'POST'),
            ('/api/v1/client-environments/1/provision-modules', 'POST'),
            ('/api/v1/sessions/100/preview', 'GET'),
            ('/api/v1/sessions/100/git/status', 'GET'),
            ('/api/v1/sessions/100/composition', 'GET'),
        ]
        headers = self._auth_header(self.valid_client_token)
        for path, method in privileged_paths:
            if method == 'GET':
                res = self.client.get(path, headers=headers)
            else:
                res = self.client.post(path, json={}, headers=headers)
            self.assertEqual(
                res.status_code, 403,
                f"Expected 403 for client on {method} {path}, got {res.status_code}"
            )

    # ── Test 5: Client with missing or invalid partner ID fails client guard ──
    def test_05_client_with_missing_or_invalid_partner_denied(self):
        # Missing partner_id
        with self.assertRaises(HTTPException) as ctx:
            require_client_user({'sub': 'c1', 'role': 'client'})
        self.assertEqual(ctx.exception.status_code, 403)
        self.assertEqual(ctx.exception.detail, "Valid client partner identity required")

        # None partner_id
        with self.assertRaises(HTTPException) as ctx:
            require_client_user({'sub': 'c2', 'role': 'client', 'partner_id': None})
        self.assertEqual(ctx.exception.status_code, 403)

        # Zero or negative partner_id
        with self.assertRaises(HTTPException) as ctx:
            require_client_user({'sub': 'c3', 'role': 'client', 'partner_id': 0})
        self.assertEqual(ctx.exception.status_code, 403)

        with self.assertRaises(HTTPException) as ctx:
            require_client_user({'sub': 'c4', 'role': 'client', 'partner_id': -5})
        self.assertEqual(ctx.exception.status_code, 403)

        # Boolean partner_id (e.g. partner_id=True from unwrap bug)
        with self.assertRaises(HTTPException) as ctx:
            require_client_user({'sub': 'c5', 'role': 'client', 'partner_id': True})
        self.assertEqual(ctx.exception.status_code, 403)

        # Staff user attempting to call client guard
        with self.assertRaises(HTTPException) as ctx:
            require_client_user({'sub': 'admin', 'role': 'admin', 'partner_id': 1})
        self.assertEqual(ctx.exception.status_code, 403)
        self.assertEqual(ctx.exception.detail, "Client portal access required")

    # ── Test 6: Valid client role with verified partner identity passes ──────
    def test_06_valid_client_with_partner_passes_client_guard(self):
        payload = {'sub': 'acme_client', 'uid': 10, 'role': 'client', 'partner_id': 42}
        result = require_client_user(payload)
        self.assertEqual(result, payload)
        self.assertEqual(result['partner_id'], 42)

    # ── Test 7: Role resolution with multiple security groups ────────────────
    def test_07_role_precedence_policy(self):
        # Admin + Client -> Admin (staff precedence wins)
        user_admin_client = _make_mock_user(**{
            'nexora_studio.group_nexora_admin': True,
            'nexora_studio.group_nexora_client': True,
        })
        self.assertEqual(PermissionService.get_primary_role(user_admin_client), 'admin')
        self.assertEqual(get_user_primary_role(user_admin_client), 'admin')

        # Developer + Client -> Developer (staff precedence wins)
        user_dev_client = _make_mock_user(**{
            'nexora_studio.group_nexora_developer': True,
            'nexora_studio.group_nexora_client': True,
        })
        self.assertEqual(PermissionService.get_primary_role(user_dev_client), 'developer')
        self.assertEqual(get_user_primary_role(user_dev_client), 'developer')

        # Super Admin + Client -> Super Admin
        user_super_client = _make_mock_user(**{
            'nexora_studio.group_nexora_super_admin': True,
            'nexora_studio.group_nexora_client': True,
        })
        self.assertEqual(PermissionService.get_primary_role(user_super_client), 'super_admin')
        self.assertEqual(get_user_primary_role(user_super_client), 'super_admin')

        # Client only -> Client
        user_client_only = _make_mock_user(**{
            'nexora_studio.group_nexora_client': True,
        })
        self.assertEqual(PermissionService.get_primary_role(user_client_only), 'client')
        self.assertEqual(get_user_primary_role(user_client_only), 'client')

    # ── Test 8: Staff login and API access functional ────────────────────────
    def test_08_staff_login_and_api_access_functional(self):
        # Staff login
        res = self.client.post('/api/v1/auth/login', json={'username': 'admin', 'password': 'secret'})
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body['role'], 'admin')
        self.assertIn('access_token', body)
        self.assertNotIn('partner_id', body)  # Staff tokens do not require partner_id

        # Staff can access /auth/me
        me_res = self.client.get('/api/v1/auth/me', headers=self._auth_header(body['access_token']))
        self.assertEqual(me_res.status_code, 200)
        self.assertEqual(me_res.json()['role'], 'admin')

        # Client login with verified partner
        client_res = self.client.post('/api/v1/auth/login', json={'username': 'client_user', 'password': 'client_secret'})
        self.assertEqual(client_res.status_code, 200)
        client_body = client_res.json()
        self.assertEqual(client_body['role'], 'client')
        self.assertEqual(client_body['partner_id'], 42)

        # Client can inspect their own identity on /auth/me
        client_me = self.client.get('/api/v1/auth/me', headers=self._auth_header(client_body['access_token']))
        self.assertEqual(client_me.status_code, 200)
        self.assertEqual(client_me.json()['role'], 'client')
        self.assertEqual(client_me.json()['partner_id'], 42)

        # But client STILL cannot access console endpoints
        forbidden_res = self.client.get('/api/v1/projects', headers=self._auth_header(client_body['access_token']))
        self.assertEqual(forbidden_res.status_code, 403)

    # ── Test 9: Generated client routes /api/v1/client/* unchanged ───────────
    def test_09_generated_client_routes_unchanged(self):
        # Public call without client token on /api/v1/client/whoami -> 401
        res = self.client.get('/api/v1/client/whoami')
        self.assertEqual(res.status_code, 401)
        self.assertEqual(res.json().get('detail'), "Client authentication required")

        # Passing Console JWT to /api/v1/client/* is rejected (different credential class)
        res_with_jwt = self.client.get('/api/v1/client/whoami', headers=self._auth_header(self.admin_token))
        # The client router expects a bearer token validated by ClientEnvironmentService
        # If client service fails or rejects it, it returns 401/502
        self.assertIn(res_with_jwt.status_code, (401, 502))

    # ── Test 10: Client permissions are strictly isolated ───────────────────
    def test_10_client_permissions_isolated(self):
        user = _make_mock_user(**{'nexora_studio.group_nexora_client': True})
        perms = PermissionService.get_permissions(user)
        reg_perms = get_user_permissions(user)

        for p in ['portal.access', 'portal.projects.read', 'portal.briefs.write', 'portal.approvals.manage']:
            self.assertIn(p, perms)
            self.assertIn(p, reg_perms)

        forbidden_perms = [
            'console.access', 'sessions.view', 'sessions.manage', 'projects.manage',
            'projects.write', 'templates.read', 'templates.manage', 'runtimes.manage',
            'odoo.backend.access', 'odoo.backend.access_limited', 'users.manage',
            'users.manage_developers', 'audit.read'
        ]
        for p in forbidden_perms:
            self.assertNotIn(p, perms, f"Client must not have {p}")
            self.assertNotIn(p, reg_perms, f"Client must not have {p}")


if __name__ == '__main__':
    unittest.main(verbosity=2)
