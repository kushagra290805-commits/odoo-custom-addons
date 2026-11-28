from odoo import models, fields, api, exceptions, _

class ResUsers(models.Model):
    _inherit = 'res.users'

    is_nexora_user = fields.Boolean(string="Is Nexora User", default=False, tracking=True)
    nexora_last_login = fields.Datetime(string="Nexora Last Login", readonly=True, tracking=True)
    must_change_password = fields.Boolean(string="Must Change Password", default=False, tracking=True)
    account_locked = fields.Boolean(string="Account Locked", default=False, tracking=True)
    failed_login_count = fields.Integer(string="Failed Login Count", default=0, tracking=True)

    def write(self, vals):
        if 'login' in vals:
            # Username is immutable unless explicitly forced by Super Admin in a specific context
            # We enforce strict immutability.
            if not self.env.context.get('force_change_username'):
                for user in self:
                    if user.login and user.login != vals['login']:
                        raise exceptions.UserError(_("Username (login) is immutable and cannot be changed."))
        
        return super(ResUsers, self).write(vals)

    @api.model
    def get_nexora_role(self, user_id):
        user = self.sudo().browse(user_id)
        if not user.exists():
            return 'none'
        from odoo.addons.nexora_studio.security.permission_registry import get_user_primary_role
        return get_user_primary_role(user)

    @api.model
    def get_nexora_user_auth_context(self, user_id):
        """Return canonical auth context for JWT issuance.
        
        Returns dict with:
        - role: primary role ('super_admin', 'admin', 'developer', 'viewer', 'client', 'none')
        - partner_id: partner ID integer if exists, else None
        - partner_name: partner display name if exists, else None
        """
        user = self.sudo().browse(user_id)
        if not user.exists():
            return {'role': 'none', 'partner_id': None, 'partner_name': None}
        from odoo.addons.nexora_studio.security.permission_registry import get_user_primary_role
        role = get_user_primary_role(user)
        partner_id = user.partner_id.id if user.partner_id else None
        partner_name = user.partner_id.name if user.partner_id else None
        return {
            'role': role,
            'partner_id': partner_id,
            'partner_name': partner_name,
        }

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('is_nexora_user') and not vals.get('password'):
                vals['must_change_password'] = True
        return super(ResUsers, self).create(vals_list)

