# -*- coding: utf-8 -*-
from odoo import models, fields, api, exceptions, _
import hashlib
import json
import re
import uuid
from datetime import timedelta

CONSULTATION_CONSENT = 'I consent to Nexora Studio contacting me about this consultation request.'

def _agency_now(env):
    # Match Odoo's UTC create_date even in Windows shell processes whose
    # fields.Datetime.now() follows the machine's local timezone.
    env.cr.execute("SELECT CURRENT_TIMESTAMP AT TIME ZONE 'UTC'")
    return env.cr.fetchone()[0]

def _bounded(value, label, minimum=0, maximum=240):
    if not isinstance(value,str) or not minimum <= len(value.strip()) <= maximum or '\x00' in value:
        raise exceptions.ValidationError(_('Invalid %s.') % label)
    return value.strip()

def _agency_admin(env):
    if not (env.su or env.user.has_group('nexora_studio.group_nexora_admin')):
        raise exceptions.AccessError(_('Agency administrator access required.'))

def _agency_actor(env, actor_id):
    actor=env['res.users'].browse(int(actor_id)).exists()
    if not actor or not actor.active or actor.get_nexora_role(actor.id) not in ('admin','super_admin'):
        raise exceptions.AccessError(_('An active agency administrator is required.'))
    return actor

class NexoraProject(models.Model):
    _name = 'nexora.project'
    _description = 'Nexora Client Project'

    name = fields.Char(string='Project Name', required=True)
    partner_id = fields.Many2one('res.partner', string='Client')
    status = fields.Selection([
        ('draft', 'Draft'),
        ('active', 'Active'),
        ('paused', 'Paused'),
        ('closed', 'Closed')
    ], string='Status', default='draft', required=True)
    request_ids = fields.One2many('nexora.project_request', 'project_id', string='Requests')
    assigned_model_id = fields.Many2one('nexora.ai_model_catalog', string='Assigned Model', help='Deterministic canonical model assignment overriding provider defaults for this project.')
    lead_environment_id = fields.Many2one(
        'nexora.client_environment', string='Preview Lead Environment', ondelete='set null', copy=False,
        groups='base.group_system,nexora_studio.group_nexora_admin,nexora_studio.group_nexora_super_admin')

    @api.model
    def create_with_request(self, data, developer_id, intake_id=None):
        """One transaction for the existing project/request/requirements/assignment bundle."""
        _agency_admin(self.env)
        developer=self.env['res.users'].browse(int(developer_id)).exists()
        if not developer or not developer.active or developer.get_nexora_role(developer.id) not in ('admin','super_admin','developer'):
            raise exceptions.ValidationError(_('Select an active agency developer or administrator.'))
        project=self.create({'name':_bounded(data.get('name'),'project name',2,160),'status':data.get('status','draft')})
        request=self.env['nexora.project_request'].browse(intake_id).exists() if intake_id else False
        if request:
            request.write({'project_id':project.id})
        else:
            request=self.env['nexora.project_request'].create({'name':'Initial Request for '+project.name,'project_id':project.id,'request_type':'new_website'})
        requirements=self.env['nexora.project_requirements'].create({
            'name':'Requirements for '+project.name,'request_id':request.id,
            **(data.get('requirements') or {})})
        request.write({'requirements_id':requirements.id})
        self.env['nexora.developer_assignment'].create({'request_id':request.id,'developer_id':developer.id,'status':'active'})
        return {'project_id':project.id,'request_id':request.id,'requirements_id':requirements.id}

    @api.constrains('lead_environment_id')
    def _check_lead_environment(self):
        service = self.env['nexora.client_environment_service']
        for project in self:
            record = project.lead_environment_id
            if record and (record.project_id != project or record.status != 'ready'
                           or 'leads' not in service._client_authorized_capabilities(record)
                           or not service._client_module_installed(record.db_name, 'crm')):
                raise exceptions.ValidationError(_('Select a ready, leads-capable environment owned by this project.'))

    @api.model
    def check_developer_access(self, project_id, developer_id):
        """Narrowly scoped elevated lookup to verify if a developer has access to a project."""
        project = self.browse(project_id)
        if not project.exists():
            return False
        # Sudo is required because developer_assignment is not normally readable by BFF
        domain = [
            ('request_id.project_id', '=', project_id),
            ('developer_id', '=', developer_id)
        ]
        count = self.env['nexora.developer_assignment'].sudo().search_count(domain)
        return count > 0

    @api.model
    def get_assigned_project_ids(self, developer_id):
        """Return a list of project IDs assigned to the developer."""
        assignments = self.env['nexora.developer_assignment'].sudo().search([('developer_id', '=', developer_id)])
        return assignments.mapped('request_id.project_id.id')


class NexoraProjectRequest(models.Model):
    _name = 'nexora.project_request'
    _description = 'Nexora Project Request'

    project_id = fields.Many2one('nexora.project', string='Project', ondelete='cascade')
    name = fields.Char(string='Request Title', required=True)
    request_type = fields.Selection([
        ('new_website', 'New Website'),
        ('redesign', 'Website Redesign'),
        ('maintenance', 'Maintenance'),
        ('bug_fix', 'Bug Fix'),
        ('feature_request', 'Feature Request'),
        ('ai_automation', 'AI Automation'),
        ('seo_work', 'SEO Work'),
        ('hosting_migration', 'Hosting Migration'),
        ('performance_optimization', 'Performance Optimization')
    ], string='Request Type', required=True)
    
    status = fields.Selection([
        ('pending', 'Pending'),
        ('approved', 'Approved'),
        ('in_progress', 'In Progress'),
        ('completed', 'Completed'),
        ('rejected', 'Rejected')
    ], string='Status', default='pending', required=True)

    requirements_id = fields.Many2one('nexora.project_requirements', string='Project Requirements', required=False, ondelete='restrict')
    assignment_ids = fields.One2many('nexora.developer_assignment', 'request_id', string='Developer Assignments')

    # Agency intake stays in its existing request owner, before project creation.
    is_agency_intake = fields.Boolean(default=False,index=True,copy=False)
    intake_receipt = fields.Char(readonly=True,copy=False,index=True)
    intake_submission_key = fields.Char(readonly=True,copy=False,index=True)
    intake_payload_hash = fields.Char(readonly=True,copy=False)
    intake_source_fingerprint = fields.Char(readonly=True,copy=False,index=True)
    intake_contact_name = fields.Char(copy=False)
    intake_email = fields.Char(copy=False)
    intake_organization = fields.Char(copy=False)
    intake_category = fields.Char(copy=False)
    intake_timeline = fields.Char(copy=False)
    intake_description = fields.Text(copy=False)
    intake_consent_at = fields.Datetime(readonly=True,copy=False)
    intake_consent_text = fields.Char(readonly=True,copy=False)
    intake_review_status = fields.Selection([('new','New'),('reviewed','Reviewed'),('closed','Closed'),('converted','Converted')],default='new',copy=False)
    intake_contact_status = fields.Selection([('not_contacted','Not contacted'),('contact_needed','Contact needed'),('contacted','Contact recorded manually')],default='not_contacted',copy=False)
    intake_review_notes = fields.Text(copy=False)
    intake_reviewed_by = fields.Many2one('res.users',readonly=True,copy=False)
    intake_reviewed_at = fields.Datetime(readonly=True,copy=False)
    _intake_submission_unique = models.Constraint('UNIQUE(intake_submission_key)','Submission key already exists.')
    _intake_receipt_unique = models.Constraint('UNIQUE(intake_receipt)','Receipt already exists.')

    @api.constrains('project_id','is_agency_intake')
    def _check_project_or_intake(self):
        for record in self:
            if not record.project_id and not record.is_agency_intake:
                raise exceptions.ValidationError(_('A project is required outside agency intake.'))

    @api.model
    def submit_consultation(self, payload, source_fingerprint):
        _agency_admin(self.env)
        if not isinstance(payload,dict) or payload.get('consent') is not True or payload.get('website'):
            return {'error':'invalid_submission'}
        try:
            key=str(uuid.UUID(payload.get('submission_key','')))
            values={k:_bounded(payload.get(k,''),k,*limits) for k,limits in {
                'name':(2,120),'email':(3,254),'organization':(0,160),'description':(20,4000),
                'category':(1,30),'timeline':(1,30)}.items()}
            if not re.fullmatch(r'[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+',values['email']):raise ValueError()
            if values['category'] not in ('webapp','headless','design','portal') or values['timeline'] not in ('immediate','1-3months','3-6months','exploratory'):raise ValueError()
            if not re.fullmatch('[a-f0-9]{64}',source_fingerprint):raise ValueError()
        except (ValueError,TypeError,AttributeError,exceptions.ValidationError):
            return {'error':'invalid_submission'}
        digest=hashlib.sha256(json.dumps(values,sort_keys=True).encode()).hexdigest()
        # Transaction lock makes concurrent retries return one committed request.
        lock=int.from_bytes(hashlib.sha256(key.encode()).digest()[:8],'big',signed=True)
        self.env.cr.execute('SELECT pg_advisory_xact_lock(%s)',(lock,))
        existing=self.search([('intake_submission_key','=',key)],limit=1)
        if existing:
            return {'receipt':existing.intake_receipt,'duplicate':True} if existing.intake_payload_hash==digest else {'error':'idempotency_conflict'}
        # Serialize quota checks across workers for this anonymous boundary.
        self.env.cr.execute('SELECT pg_advisory_xact_lock(%s)',(73191024,))
        now=_agency_now(self.env)
        recent=now-timedelta(hours=1)
        if self.search_count([('is_agency_intake','=',True),('intake_source_fingerprint','=',source_fingerprint),('create_date','>=',recent)])>=5:
            return {'error':'rate_limited'}
        if self.search_count([('is_agency_intake','=',True),('create_date','>=',now-timedelta(days=1))])>=100:
            return {'error':'rate_limited'}
        request=self.create({'name':'Consultation — '+(values['organization'] or values['name']),
            'request_type':'new_website','is_agency_intake':True,'intake_receipt':str(uuid.uuid4()),
            'intake_submission_key':key,'intake_payload_hash':digest,'intake_source_fingerprint':source_fingerprint,
            'intake_contact_name':values['name'],'intake_email':values['email'],'intake_organization':values['organization'],
            'intake_category':values['category'],'intake_timeline':values['timeline'],'intake_description':values['description'],
            'intake_consent_at':now,'intake_consent_text':CONSULTATION_CONSENT})
        return {'receipt':request.intake_receipt,'duplicate':False}

    def review_consultation(self, data, actor_id):
        self.ensure_one();_agency_admin(self.env)
        _agency_actor(self.env,actor_id)
        if not self.is_agency_intake:raise exceptions.ValidationError(_('Not an agency consultation.'))
        self.env.cr.execute('SELECT id FROM nexora_project_request WHERE id=%s FOR UPDATE',(self.id,));self.invalidate_recordset()
        if self.intake_review_status=='converted' and data.get('review_status')!='converted':
            raise exceptions.ValidationError(_('Converted intake must retain its conversion status.'))
        if data.get('review_status')=='converted' and not self.project_id:
            raise exceptions.ValidationError(_('Convert validated requirements before marking conversion.'))
        if data.get('review_status') not in ('new','reviewed','closed','converted') or data.get('contact_status') not in ('not_contacted','contact_needed','contacted'):
            raise exceptions.ValidationError(_('Invalid review status.'))
        self.write({'intake_review_status':data['review_status'],'intake_contact_status':data['contact_status'],
            'intake_review_notes':_bounded(data.get('notes',''),'notes',0,2000),
            'intake_reviewed_by':int(actor_id),'intake_reviewed_at':_agency_now(self.env)})
        return True

    def convert_consultation(self, data, actor_id):
        self.ensure_one();_agency_admin(self.env)
        _agency_actor(self.env,actor_id)
        self.env.cr.execute('SELECT id FROM nexora_project_request WHERE id=%s FOR UPDATE',(self.id,));self.invalidate_recordset()
        if not self.is_agency_intake:raise exceptions.ValidationError(_('Not an agency consultation.'))
        values=self.env['nexora.project_requirements']._validated_consultation_values(data)
        if self.project_id:
            if any((self.requirements_id[key] or '')!=value for key,value in values.items()):
                return {'error':'conversion_conflict'}
            return {'project_id':self.project_id.id,'request_id':self.id,'requirements_id':self.requirements_id.id,'duplicate':True}
        if self.intake_review_status!='reviewed':raise exceptions.ValidationError(_('Review the consultation before conversion.'))
        result=self.env['nexora.project'].create_with_request({'name':values['business_name'],'requirements':values},int(actor_id),self.id)
        self.requirements_id.write({'validation_state':'validated','validated_by':int(actor_id),'validated_at':_agency_now(self.env)})
        self.write({'status':'approved','intake_review_status':'converted'})
        return {**result,'duplicate':False}


class NexoraProjectRequirements(models.Model):
    _name = 'nexora.project_requirements'
    _description = 'Project Requirements (Business Source of Truth)'

    name = fields.Char(string='Reference Name', required=True)
    request_id = fields.Many2one('nexora.project_request', string='Project Request', required=True, ondelete='cascade')
    
    business_name = fields.Char(string='Business Name')
    industry = fields.Char(string='Industry')
    company_description = fields.Text(string='Company Description')
    branding_details = fields.Text(string='Branding & Colors')
    required_pages = fields.Text(string='Required Pages')
    required_features = fields.Text(string='Required Features')
    integrations = fields.Text(string='Integrations')
    seo_preferences = fields.Text(string='SEO Preferences')
    client_notes = fields.Text(string='Client Notes')
    validation_state = fields.Selection([('draft','Draft'),('validated','Validated')],default='draft')
    validated_by = fields.Many2one('res.users',readonly=True)
    validated_at = fields.Datetime(readonly=True)

    @api.model
    def _validated_consultation_values(self, data):
        return {key:_bounded(data.get(key,''),key,minimum,maximum) for key,minimum,maximum in (
            ('business_name',2,160),('industry',2,160),('required_pages',2,1000),('required_features',5,4000),('company_description',0,4000))}


class NexoraDeveloperAssignment(models.Model):
    _name = 'nexora.developer_assignment'
    _description = 'Developer Assignment'

    request_id = fields.Many2one('nexora.project_request', string='Project Request', required=True, ondelete='cascade')
    developer_id = fields.Many2one('res.users', string='Assigned Developer', required=True)
    
    status = fields.Selection([
        ('assigned', 'Assigned'),
        ('active', 'Active'),
        ('blocked', 'Blocked'),
        ('completed', 'Completed'),
        ('reassigned', 'Reassigned')
    ], string='Status', default='assigned', required=True)

    builder_session_id = fields.Many2one('nexora.builder_session', string='Builder Session')

