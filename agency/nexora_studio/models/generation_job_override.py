# -*- coding: utf-8 -*-
from odoo import models, fields, api

class GenerationJobOverride(models.Model):
    _inherit = 'nexora.generation_job'

    builder_session_id = fields.Many2one('nexora.builder_session', string='Builder Session', ondelete='cascade')
    assigned_model_id = fields.Many2one('nexora.ai_model_catalog', string='Assigned Model', help='Deterministic canonical model assignment overriding provider defaults for this job.')
    temperature = fields.Float(string='Temperature', default=0.7)
    capability_requirements = fields.Char(string='Capability Requirements')
    priority = fields.Integer(string='Priority', default=10)

    def write(self, vals):
        old_statuses = {job.id: job.status for job in self} if 'status' in vals else {}
        res = super().write(vals)
        if 'status' in vals:
            for job in self:
                if vals['status'] == old_statuses.get(job.id):
                    continue
                event_type = None
                if vals['status'] in ('running', 'running_sync'):
                    event_type = 'ai.execution.started'
                elif vals['status'] in ('done', 'completed'):
                    event_type = 'ai.execution.completed'
                elif vals['status'] in ('failed', 'error', 'cancelled'):
                    event_type = 'ai.execution.failed'
                
                if event_type:
                    self.env['nexora.runtime_event'].create({
                        'generation_job_id': job.id,
                        'builder_session_id': job.builder_session_id.id,
                        'runtime_type': 'ai',
                        'event_type': event_type,
                        'message': f"Generation job {vals['status']}"
                    })
        return res

    def action_start_generation(self):
        super().action_start_generation()
        for record in self:
            self.env['nexora.generation_orchestrator'].execute_job(record)
        return True

    def action_rollback(self):
        super().action_rollback()
        for record in self:
            self.env['nexora.generation_orchestrator'].rollback_job(record)
        return True
