from odoo import api, models
from odoo.exceptions import AccessError, ValidationError
from .commit_finished_build import BuildScope, commit_finished_build

class CanonicalSave(models.AbstractModel):
    _inherit = 'nexora.builder_session_service'

    @api.private
    def _persist_canonical_version(self, session, values, *, frontend_build=None, require_frontend_build=False):
        if require_frontend_build and (frontend_build is None or not session._frontend_canary_enabled()):
            raise ValidationError('Required visual review build is unavailable.')
        if frontend_build is None:
            return super()._persist_canonical_version(session, values)
        if values.get('session_id') != session.id:
            raise ValidationError('Canonical save belongs to a different session.')
        expected, result = frontend_build
        with self.env.cr.savepoint():
            if require_frontend_build:
                if type(expected) is not BuildScope:
                    raise ValidationError('Invalid generated build scope.')
                session.check_access('write')
                if session.env.uid != self.env.uid or session.env.su or session.create_uid.id != self.env.uid:
                    raise AccessError('The canonical owner must save the generated frontend.')
                self.env.cr.execute('SELECT id FROM nexora_builder_session WHERE id=%s FOR UPDATE', [session.id])
                if not self.env.cr.fetchone():
                    raise ValidationError('Generated review session is unavailable.')
                head = self.env['nexora.frontend_head'].sudo().search([('session_id','=',session.id)],limit=1)
                if (head.revision_id.id or 0) != expected.expected_head:
                    raise ValidationError('Generated frontend changed before save.')
            version = super()._persist_canonical_version(session, values)
            enabled = session._frontend_canary_enabled()
            if require_frontend_build and not enabled:
                raise ValidationError('Visual review scope was disabled during save.')
            if enabled:
                receipt = commit_finished_build(session, expected, result)
                if not receipt:
                    raise ValidationError('Saved frontend could not be confirmed.')
            return version
