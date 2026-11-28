"""Dedicated Save-for-Review action for the server-owned disposable React template."""
import json
import os
from pathlib import Path
import subprocess
from uuid import uuid4

from odoo import models
from odoo.exceptions import AccessError, ValidationError

from .commit_finished_build import BuildScope, FinishedBuild
from .react_saved_capture import accept_react_build
from .saved_frontend import REACT_PROFILE, _seal

_BUILDER = Path(__file__).with_name('build_review_fixture.mjs')
_NODE = Path(r'C:\Program Files\nodejs\node.exe')


class ConsoleReviewCanary(models.Model):
    _inherit = 'nexora.builder_session'

    def _check_console_review_fixture(self, expected_uid):
        self.ensure_one()
        if (self.env.su or type(expected_uid) is not int or expected_uid != self.env.uid
                or not self.env.user.active or not self.env.user.has_group('nexora_studio.group_nexora_admin')
                or not self._frontend_canary_enabled()):
            raise AccessError('Review save unavailable.')
        self.check_access('write')
        if (self.create_uid.id != self.env.uid or not self.active or self.closed_at
                or not self.project_id or not self.workspace_id):
            raise AccessError('Canary session owner required.')
        self.project_id.check_access('read')
        self.workspace_id.check_access('read')

    def get_console_review_fixture(self, expected_uid):
        self._check_console_review_fixture(expected_uid)
        head = self.env['nexora.frontend_head'].sudo().search([('session_id','=',self.id)],limit=1)
        return {'frontend_revision_id':head.revision_id.id or 0}


    def save_console_review_fixture(self, copy, expected_head, expected_uid):
        self._check_console_review_fixture(expected_uid)
        if (type(expected_head) is not int or expected_head < 0 or type(copy) is not dict
                or set(copy) != {'home','details'} or any(type(v) is not str or not 1 <= len(v) <= 120
                or not v.isprintable() or not v.strip() for v in copy.values())):
            raise ValidationError('Expected a saved revision and two short headings.')
        try:
            result = subprocess.run([str(_NODE), str(_BUILDER)], input=json.dumps(copy),
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding='ascii', timeout=15,
                cwd=_BUILDER.parent, env={k: os.environ[k] for k in ('SystemRoot','TEMP','TMP','USERPROFILE')
                    if k in os.environ}, creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            if result.returncode or not 0 < len(result.stdout) < 1_300_000:
                raise ValueError('Invalid build output')
            members = json.loads(result.stdout)
            _, digest = _seal(accept_react_build(members), REACT_PROFILE)
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            raise ValidationError('The review build did not finish; nothing was committed.') from exc

        self.env.cr.execute('SELECT id FROM nexora_builder_session WHERE id=%s FOR UPDATE', [self.id])
        if not self.env.cr.fetchone():
            raise AccessError('Canary session unavailable.')
        self.invalidate_recordset(['active','closed_at','project_id','workspace_id','active_version_id'], flush=False)
        self.check_access('write')
        if not self.active or self.closed_at or not self._frontend_canary_enabled():
            raise AccessError('Canary session unavailable.')
        heads = self.env['nexora.frontend_head'].sudo()
        head = heads.search([('session_id','=',self.id)], limit=1)
        actual = head.revision_id.id or 0
        if actual != expected_head:
            raise ValidationError('The saved frontend changed; refresh before saving.')
        if head and self.env['nexora.frontend_revision'].sudo().search_count([
                ('scope_id','=',head.id), ('profile','=',REACT_PROFILE), ('digest','=',digest)]):
            raise ValidationError('This exact review build was already saved.')
        scope = BuildScope(self.id, self.project_id.id, self.workspace_id.id, uuid4().hex, actual, REACT_PROFILE)
        service = self.env['nexora.builder_session_service']
        version = service._persist_canonical_version(self, {
            'name': 'Saved React review canary',
            'session_id': self.id, 'parent_version_id': self.active_version_id.id or False,
            'content_data': json.dumps({'canary_copy': copy}), 'approval_status':'pending',
        }, frontend_build=(scope, FinishedBuild(scope, 0, members)))
        current = heads.search([('session_id','=',self.id)], limit=1).revision_id
        if not current or current.id == actual or current.digest != digest:
            raise ValidationError('The build was not attached to the save.')
        return {'status':'review_pending', 'version_id':version.id, 'frontend_revision_id':current.id}
