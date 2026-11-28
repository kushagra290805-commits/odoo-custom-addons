"""Canonical immutable static frontend packages. Never reads or writes workspace files."""
import base64
import hashlib
import json
import re
from .generated_spa_capture import PROFILE as SPA_PROFILE, check_routes, check_spa_files
from .vite_saved_handoff import UnsupportedBuild

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError

PROFILE = 'static-two-pages-v1'
REACT_PROFILE = 'react-two-pages-capture-v1'
_REACT_JS = re.compile(r'assets/[A-Za-z0-9_-]{1,100}\.js')
PATHS = frozenset({'index.html', 'details/index.html', 'site.css'})
MAX_FILE = 16_384


def _seal(files, profile):
    if type(files) is not dict or any(type(name) is not str for name in files):
        raise ValidationError('Unsupported or incomplete frontend package.')
    if profile == SPA_PROFILE:
        try:
            check_spa_files(files)
        except (UnsupportedBuild, UnicodeError) as exc:
            raise ValidationError('Invalid generated frontend package.') from exc
        raw = json.dumps({k:base64.b64encode(v).decode('ascii') for k,v in files.items()},sort_keys=True,separators=(',',':')).encode('ascii')
        return raw, hashlib.sha256(raw).hexdigest()
    extra = files.keys() - PATHS
    if not PATHS <= files.keys() or not (
            (profile == PROFILE and not extra) or
            (profile == REACT_PROFILE and len(extra) == 1 and _REACT_JS.fullmatch(next(iter(extra))))):
        raise ValidationError('Unsupported or incomplete frontend package.')
    for path, blob in files.items():
        limit = (900_000 if path in extra else 32_768) if profile == REACT_PROFILE else MAX_FILE
        if type(blob) is not bytes or not 0 < len(blob) <= limit:
            raise ValidationError('Invalid static frontend file.')
        try:
            blob.decode('utf-8', errors='strict')
        except UnicodeDecodeError:
            raise ValidationError('Invalid static frontend encoding.') from None
    raw = json.dumps({k: base64.b64encode(v).decode('ascii') for k, v in files.items()},
                     sort_keys=True, separators=(',', ':')).encode('ascii')
    return raw, hashlib.sha256(raw).hexdigest()


class FrontendRevision(models.Model):
    _name = 'nexora.frontend_revision'
    _description = 'Immutable saved frontend revision'

    scope_id = fields.Many2one('nexora.frontend_head', required=True, ondelete='restrict')
    prior_id = fields.Many2one('nexora.frontend_revision', ondelete='restrict')
    digest = fields.Char(required=True)
    profile = fields.Char(required=True, default=PROFILE)
    package = fields.Binary(required=True, attachment=False)
    review_routes = fields.Json()
    _unique_digest = models.Constraint('UNIQUE(scope_id, profile, digest)', 'Package already committed.')

    def write(self, vals):
        raise AccessError('Saved frontend revisions are immutable.')

    def unlink(self):
        raise AccessError('Saved frontend revisions are immutable.')


class FrontendHead(models.Model):
    _name = 'nexora.frontend_head'
    _description = 'Canonical current saved frontend revision'

    project_id = fields.Many2one('nexora.project', required=True, ondelete='restrict')
    workspace_id = fields.Many2one('nexora.workspace', required=True, ondelete='restrict')
    session_id = fields.Many2one('nexora.builder_session', required=True, ondelete='restrict')
    revision_id = fields.Many2one('nexora.frontend_revision', ondelete='restrict')
    _unique_scope = models.Constraint('UNIQUE(project_id, workspace_id)', 'Scope already has a canonical frontend owner.')
    _unique_session = models.Constraint('UNIQUE(session_id)', 'Session already owns a frontend scope.')


class FrontendReviewIntent(models.Model):
    _name = 'nexora.frontend_review_intent'
    _description = 'Inert frontend review intent (no dispatch)'

    revision_id = fields.Many2one('nexora.frontend_revision', required=True, ondelete='restrict')
    profile = fields.Char(required=True, default=PROFILE)
    _unique_intent = models.Constraint('UNIQUE(revision_id,profile)', 'Review intent already exists.')


class BuilderSession(models.Model):
    _inherit = 'nexora.builder_session'

    @api.private
    def _frontend_canary_enabled(self):
        self.ensure_one()
        cfg = self.env['ir.config_parameter'].sudo()
        return (cfg.get_param('nexora.saved_static_frontend') == '1'
                and cfg.get_param('nexora.saved_frontend_canary_session') == str(self.id))

    @api.private
    def _commit_saved_static_frontend(self, expected_head, files):
        return self._commit_saved_frontend_package(expected_head, files, PROFILE)

    @api.private
    def _commit_saved_react_frontend(self, expected_head, files):
        return self._commit_saved_frontend_package(expected_head, files, REACT_PROFILE)

    @api.private
    def _commit_saved_frontend_package(self, expected_head, files, profile, routes=()):
        """Only a trusted in-process build owner may supply finalized bytes."""
        self.ensure_one()
        if not self._frontend_canary_enabled():
            return None
        if self.env.su or not self.env.user.active or not self.env.user.has_group('base.group_user'):
            raise AccessError('Ordinary internal actor required.')
        if type(expected_head) is not int or expected_head < 0:
            raise ValidationError('Expected frontend revision required.')
        self.check_access('write')
        routes = list(check_routes(routes)) if profile == SPA_PROFILE else []
        raw, digest = _seal(files, profile)
        # Serialize on the exact existing session before reading scope; a
        # unique scope row also prevents simultaneous claims by two sessions.
        self.flush_recordset(['project_id', 'workspace_id'])
        self.env.cr.execute('SELECT id FROM nexora_builder_session WHERE id=%s FOR UPDATE', [self.id])
        if not self.env.cr.fetchone():
            raise AccessError('Session unavailable.')
        self.invalidate_recordset(['project_id', 'workspace_id'], flush=False)
        self.check_access('write')
        if self.create_uid.id != self.env.uid or not self.project_id or not self.workspace_id:
            raise AccessError('Canonical owner and exact session scope required.')
        self.project_id.check_access('read')
        self.workspace_id.check_access('read')
        heads = self.env['nexora.frontend_head'].sudo()
        revisions = self.env['nexora.frontend_revision'].sudo()
        intents = self.env['nexora.frontend_review_intent'].sudo()
        with self.env.cr.savepoint():
            head = heads.search([('project_id','=',self.project_id.id),
                                 ('workspace_id','=',self.workspace_id.id)], limit=1)
            if head and head.session_id.id != self.id:
                raise AccessError('Another session owns this frontend scope.')
            if head:
                prior = revisions.search([('scope_id','=',head.id),('profile','=',profile),('digest','=',digest)], limit=1)
                if prior:
                    if ((prior.prior_id.id or 0) != expected_head or prior.package != raw or (prior.review_routes or []) != routes
                            or intents.search_count([('revision_id','=',prior.id),('profile','=',profile)]) != 1):
                        raise ValidationError('Saved frontend replay conflicts with the prior commit.')
                    return prior.id, head.revision_id.id
            current = (head.revision_id.id or 0) if head else 0
            if current != expected_head:
                raise ValidationError('Saved frontend changed; refresh before committing.')
            if not head:
                head = heads.create({'project_id': self.project_id.id,
                                     'workspace_id': self.workspace_id.id,'session_id': self.id})
            revision = revisions.create({'scope_id':head.id,'prior_id':current or False,
                                         'digest':digest,'package':raw,'profile':profile,'review_routes':routes})
            intents.create({'revision_id':revision.id,'profile':profile})
            head.write({'revision_id':revision.id})
            return revision.id, revision.id


    @api.private
    def _read_saved_generated_spa(self, expected_head):
        return self._read_saved_frontend_package(expected_head, self.env.uid, True, SPA_PROFILE)

    def read_saved_static_frontend(self, expected_head, expected_uid, include_package=False):
        """Natively authenticated actor; expected_uid never chooses the actor."""
        return self._read_saved_frontend_package(expected_head, expected_uid, include_package, PROFILE)

    @api.private
    def _read_saved_react_for_capture(self, expected_head):
        return self._read_saved_frontend_package(expected_head, self.env.uid, True, REACT_PROFILE)

    @api.private
    def _read_saved_frontend_package(self, expected_head, expected_uid, include_package, profile):
        self.ensure_one()
        if not self._frontend_canary_enabled():
            return False
        if (self.env.su or type(expected_uid) is not int or self.env.uid != expected_uid
                or not self.env.user.active or type(expected_head) is not int or expected_head <= 0
                or type(include_package) is not bool):
            raise AccessError('Saved frontend access unavailable.')
        self.check_access('read')
        if not self.active or self.closed_at or not self.project_id or not self.workspace_id:
            return False
        self.project_id.check_access('read')
        self.workspace_id.check_access('read')
        if self.env.user.get_nexora_role(self.env.uid) == 'developer':
            if not self.env['nexora.workspace_file_service']._lock_assigned_developer_save(self.id, self.workspace_id.id):
                return False
        elif not self.env.user.has_group('base.group_user') or self.create_uid.id != self.env.uid:
            return False
        head = self.env['nexora.frontend_head'].sudo().search([
            ('session_id','=',self.id), ('project_id','=',self.project_id.id),
            ('workspace_id','=',self.workspace_id.id), ('revision_id','=',expected_head),
        ], limit=1)
        revision = head.revision_id
        if not revision or revision.scope_id != head or revision.profile != profile:
            return False
        if not include_package:
            return True
        blob = revision.with_context(bin_size=False).package
        if (type(blob) is not bytes or not 0 < len(blob) <= (2_410_000 if profile == SPA_PROFILE else 1_300_000 if profile == REACT_PROFILE else 70_000)
                or hashlib.sha256(blob).hexdigest() != revision.digest):
            return False
        return {'session_id':self.id,'revision_id':revision.id,
                'digest':revision.digest,'package':blob.decode('ascii'), **({'routes':list(check_routes(revision.review_routes))} if profile==SPA_PROFILE else {})}

