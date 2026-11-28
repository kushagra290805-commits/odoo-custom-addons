# -*- coding: utf-8 -*-
from odoo import models, fields, api
import uuid

class BuilderWorkspaceVersion(models.Model):
    _name = 'nexora.builder.workspace.version'
    _description = 'Builder Workspace Version'
    _order = 'create_date desc, version_number desc, id desc'

    name = fields.Char(string='Name', required=True)
    version_uuid = fields.Char(string='Version UUID', default=lambda self: str(uuid.uuid4()), readonly=True, required=True, copy=False)
    version_number = fields.Integer(string='Version Number', required=True, default=1)
    
    session_id = fields.Many2one('nexora.builder_session', string='Builder Session', required=True, ondelete='cascade')
    parent_version_id = fields.Many2one('nexora.builder.workspace.version', string='Parent Version', ondelete='set null')
    execution_plan_id = fields.Many2one('nexora.builder.execution_plan', string='Execution Plan', ondelete='set null')
    
    change_summary = fields.Text(string='Change Summary')
    approval_status = fields.Selection([
        ('pending', 'Pending Approval'),
        ('partial', 'Partially Approved'),
        ('approved', 'Approved'),
        ('rejected', 'Rejected'),
        ('auto_committed', 'Auto-Committed (System)')
    ], string='Approval Status', default='auto_committed')
    
    snapshot_hash = fields.Char(string='Snapshot Hash', readonly=True)
    author_id = fields.Many2one('res.users', string='Author', default=lambda self: self.env.user)
    
    # JSON Payloads acting as the canonical source of truth
    component_tree_data = fields.Text(string='Component Tree (JSON)', default='{}')
    theme_data = fields.Text(string='Theme Data (JSON)', default='{}')
    assets_data = fields.Text(string='Assets Data (JSON)', default='{}')
    content_data = fields.Text(string='Content Data (JSON)', default='{}')
    layout_data = fields.Text(string='Layout Data (JSON)', default='{}')

    @staticmethod
    def _snapshot_digest(values):
        """Existing serialized snapshot identity; not the full review identity."""
        import hashlib
        payload = '|'.join(str(values.get(key, '{}') or '{}') for key in (
            'component_tree_data', 'theme_data', 'assets_data', 'layout_data', 'content_data'))
        return hashlib.sha256(payload.encode('utf-8')).hexdigest()

    def get_review_evidence(self):
        """Read the review saved with THIS unchanged version; never inherit it."""
        import json
        self.ensure_one()
        result = {'session_id': self.session_id.id, 'version_id': self.id,
                  'snapshot_hash': self.snapshot_hash, 'snapshot_valid': False,
                  'approval_status': self.approval_status, 'review_message': None}
        values = {key: getattr(self, key) or '{}' for key in (
            'component_tree_data', 'theme_data', 'assets_data', 'layout_data', 'content_data')}
        try:
            if any(not isinstance(json.loads(value), dict) for value in values.values()):
                return result
            if self.snapshot_hash != self._snapshot_digest(values):
                return result
            result['snapshot_valid'] = True
            summary = self.change_summary
            if not isinstance(summary, str) or len(summary) > 12000:
                return result
            review = json.loads(summary).get('review')
            if isinstance(review, dict):
                message = json.dumps({'review_result': review})
                if len(message) <= 8000:
                    result['review_message'] = message
        except (ValueError, TypeError, AttributeError):
            pass
        return result
    
    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get('snapshot_hash'):
                vals['snapshot_hash'] = self._snapshot_digest(vals)
        return super().create(vals_list)
