# -*- coding: utf-8 -*-
import uuid
import json
from odoo import models, api
import logging
from ..models.runtime_event_constants import RuntimeEvents

_logger = logging.getLogger(__name__)

class ProjectPlannerService(models.AbstractModel):
    _name = 'nexora.project_planner_service'
    _description = 'Project Planner Service (Meta-Orchestrator)'

    @api.model
    def start_planning(self, session_id, requirements):
        """
        Initializes a generation job exclusively for planning stages and invokes
        the Generation Orchestrator to run them.
        """
        session = self.env['nexora.builder_session'].browse(int(session_id))
        if not session.exists():
            return {'status': 'error', 'error': 'Session not found'}

        # Check the existing runtime configuration owner before paid planning.
        # Validation is read-only; planning must not silently lock/edit it.
        try:
            self.env['nexora.builder_configuration_service'].validate_configuration(
                session.builder_configuration_id.id)
        except Exception as exc:
            return {'status': 'error', 'error': str(exc)}

        # Derive workspace path from session
        workspace_path = getattr(session, 'workspace_path', None) or f'/tmp/nexora_workspace/{session.id}'

        # Create a unique pipeline code that won't conflict with existing ones
        pipeline_code = f'PLAN_{session.id}_{uuid.uuid4().hex[:8]}'

        # Create a planning pipeline with the required planning stages
        pipeline = self.env['nexora.generation_pipeline'].create({
            'name': f'Planning Pipeline for {session.name}',
            'code': pipeline_code,
            'description': 'Dynamically created planning pipeline',
            'metadata_json': '{"completion_policy": {"status": "developer_review", "current_stage": "Awaiting Review"}}',
            'stage_ids': [
                (0, 0, {
                    'sequence': 10,
                    'name': 'Generate Project Blueprint',
                    'code': 'planner_blueprint',
                    'stage_type': 'planner_blueprint',
                    'service_name': 'nexora.ai_generation_stage.planner_blueprint'
                }),
                (0, 0, {
                    'sequence': 20,
                    'name': 'Generate Execution Plan',
                    'code': 'planner_execution',
                    'stage_type': 'planner_execution',
                    'service_name': 'nexora.ai_generation_stage.planner_execution'
                }),
            ]
        })

        # Retrieve the primary provider and its default model to persist in the job metadata
        adapters = self.env['nexora.ai_provider_manager']._get_adapters()
        cost_router = self.env['nexora.ai_cost_router']
        fallback_chain = cost_router.get_fallback_chain('medium') # Planner usually uses complex/medium
        
        provider_key = fallback_chain[0] if fallback_chain else 'openrouter'
        model = 'unknown'
        try:
            adapter = self.env['nexora.ai_provider_manager'].get_adapter(provider_key)
            model = self.env['nexora.ai_configuration_service'].get_active_model(provider_key) or 'unknown'
            # Layer 2 Validation: Abort immediately if model is invalid or unavailable
            self.env['nexora.ai_provider_manager'].validate_model(provider_key, model)
        except Exception as e:
            # Catch the validation error and return it cleanly
            return {'status': 'error', 'error': f"Provider Configuration Error: {str(e)}"}
        # Create Generation Job with all required fields
        job_uuid = str(uuid.uuid4())
        job = self.env['nexora.generation_job'].create({
            'name': f'Planning Job — {session.name}',
            'job_uuid': job_uuid,
            'builder_session_id': session.id,
            'pipeline_id': pipeline.id,
            'target_workspace_path': workspace_path,
            'status': 'queued',
            'metadata_json': json.dumps({
                'requirements': requirements,
                'session_id': session.id,
                'ai_provider': provider_key,
                'ai_model': model,
                'requested_provider': provider_key,
                'requested_model': model,
                'execution_role': 'executor',
            })
        })

        # Emit planning started event
        self.env['nexora.runtime_event'].create({
            'builder_session_id': session.id,
            'runtime_type': 'ai',
            'event_type': RuntimeEvents.PLANNER_STARTED,
            'message': f'Planning job {job_uuid} queued for session {session.name}.',
        })

        # Mark any prior execution plan as validating so stale plans are not used while re-planning
        plan_model = self.env.get('nexora.execution_plan')
        if plan_model is not None:
            try:
                plan_tbl = plan_model.sudo() if hasattr(plan_model, 'sudo') else plan_model
                prior_plans = plan_tbl.search([('builder_session_id', '=', session.id)])
                for p in prior_plans:
                    if getattr(p, 'status', None) in ('validated', 'completed', 'failed'):
                        p.write({'status': 'validating'})
            except Exception as e:
                _logger.warning("Could not mark prior execution plans as validating for session %s: %s", session.id, e)

        # Launch the Generation Orchestrator — pass the job record (not ID)
        orchestrator = self.env['nexora.generation_orchestrator']
        try:
            orchestrator.execute_job(job)
            if getattr(job, 'status', None) in ('failed', 'error', 'cancelled'):
                err_msg = getattr(job, 'error_message', None) or 'Planner orchestration failed'
                if plan_model is not None:
                    try:
                        plan_tbl = plan_model.sudo() if hasattr(plan_model, 'sudo') else plan_model
                        for p in plan_tbl.search([('builder_session_id', '=', session.id)]):
                            if getattr(p, 'status', None) == 'validating':
                                p.write({'status': 'failed'})
                    except Exception:
                        pass
                self.env['nexora.runtime_event'].create({
                    'builder_session_id': session.id,
                    'runtime_type': 'ai',
                    'event_type': RuntimeEvents.PLANNER_FAILED,
                    'message': f"Planner orchestration failed: {err_msg}",
                })
                return {'status': 'error', 'error': str(err_msg)}
            return {'status': 'success', 'job_id': job.id, 'job_uuid': job_uuid}
        except Exception as e:
            _logger.error(f"Failed to run planner job: {e}")
            if plan_model is not None:
                try:
                    plan_tbl = plan_model.sudo() if hasattr(plan_model, 'sudo') else plan_model
                    for p in plan_tbl.search([('builder_session_id', '=', session.id)]):
                        if getattr(p, 'status', None) == 'validating':
                            p.write({'status': 'failed'})
                except Exception:
                    pass
            self.env['nexora.runtime_event'].create({
                'builder_session_id': session.id,
                'runtime_type': 'ai',
                'event_type': RuntimeEvents.PLANNER_FAILED,
                'message': f"Planner orchestration failed: {e}",
            })
            return {'status': 'error', 'error': str(e)}


    @api.model
    def get_session_requirements(self, session_id):
        """Return the latest persisted planning requirements dict for a builder session."""
        try:
            target_sid = int(session_id)
            job_model = self.env['nexora.generation_job']
            job_tbl = job_model.sudo() if hasattr(job_model, 'sudo') else job_model
            jobs = job_tbl.search(
                [('builder_session_id', '=', target_sid)],
                order='id desc',
                limit=10,
            )
            fallback_reqs = {}
            for job in jobs:
                raw_job_sid = getattr(job, 'builder_session_id', None)
                job_sid = getattr(raw_job_sid, 'id', raw_job_sid)
                if job_sid is not None and job_sid is not False and int(job_sid) != target_sid:
                    continue
                if not getattr(job, 'metadata_json', None):
                    continue
                try:
                    meta = json.loads(job.metadata_json)
                except Exception:
                    continue
                if not isinstance(meta, dict):
                    continue
                meta_sid = meta.get('session_id')
                if meta_sid is not None and int(meta_sid) != target_sid:
                    continue
                reqs = meta.get('requirements')
                if isinstance(reqs, dict) and any(str(v).strip() for v in reqs.values() if v is not None):
                    job_status = getattr(job, 'status', None)
                    if job_status not in ('failed', 'error', 'cancelled'):
                        return reqs
                    if not fallback_reqs:
                        fallback_reqs = reqs
            return fallback_reqs
        except Exception as e:
            _logger.warning("Failed to read session planning requirements for %s: %s", session_id, e)
        return {}

    @api.model
    def get_plan_status(self, session_id):
        target_sid = int(session_id)
        reqs = self.get_session_requirements(target_sid)
        plan_model = self.env['nexora.execution_plan']
        plan_tbl = plan_model.sudo() if hasattr(plan_model, 'sudo') else plan_model
        plan = plan_tbl.search(
            [('builder_session_id', '=', target_sid)],
            order='id desc',
            limit=1,
        )

        session_status = None
        has_active_version = False
        session_model = self.env.get('nexora.builder_session') if hasattr(self.env, 'get') else None
        if session_model is not None:
            try:
                sess_tbl = session_model.sudo() if hasattr(session_model, 'sudo') else session_model
                sess = sess_tbl.browse(target_sid)
                if sess and (not hasattr(sess, 'exists') or sess.exists()):
                    session_status = getattr(sess, 'status', None)
                    has_active_version = bool(getattr(sess, 'active_version_id', False))
            except Exception:
                pass

        if not plan:
            res = {'status': 'not_found'}
            if reqs:
                res['requirements'] = reqs
            if session_status:
                res['session_status'] = session_status
                res['has_active_version'] = has_active_version
            return res
            
        stages_data = []
        for stage in (getattr(plan, 'stage_ids', None) or []):
            tasks_data = []
            for task in (getattr(stage, 'task_ids', None) or []):
                tasks_data.append({
                    'name': task.name,
                    'objective': task.objective,
                    'required_capability': task.required_capability,
                    'status': task.status
                })
            stages_data.append({
                'name': stage.name,
                'sequence': stage.sequence,
                'status': stage.status,
                'tasks': tasks_data
            })
            
        blueprint = getattr(plan, 'project_blueprint_id', None) or getattr(plan, 'blueprint_id', None)
        effective_status = plan.status
        if session_status in ('preparing', 'generating') and effective_status == 'validated':
            effective_status = 'executing'

        result = {
            'status': effective_status,
            'plan_id': getattr(plan, 'id', None),
            'blueprint': {
                'information_architecture': blueprint.information_architecture if blueprint else '',
                'seo_requirements': blueprint.seo_requirements if blueprint else ''
            },
            'stages': stages_data
        }
        if reqs:
            result['requirements'] = reqs
        if session_status:
            result['session_status'] = session_status
            result['has_active_version'] = has_active_version
        return result
