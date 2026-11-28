import logging
from typing import Any, Optional
from odoo.addons.nexora_studio.services.generation.core.generation_context import GenerationContext, WebsiteGenerationArtifact
from odoo.addons.nexora_studio.services.generation.core.generation_state_manager import GenerationStateManager
from odoo.addons.nexora_studio.services.generation.pipeline.website_generation_pipeline import WebsiteGenerationPipeline

_logger = logging.getLogger(__name__)

class GenerationCoordinator:
    """
    Coordinates the execution of the generation process between the BuilderSessionService
    and the underlying WebsiteGenerationPipeline. Handles locking, initial state, and error boundaries.

    Phase 20A (P0-03): Injects an existing nexora.project_blueprint (produced by the Planner)
    into the WebsiteGenerationArtifact before pipeline execution so that generation does not
    rebuild planning from scratch when planning has already run.
    """
    def _record_supervisor_review(self, session, summary):
        """Allowlisted structured outcome; never retain response text/prompts."""
        import json
        env = getattr(self.orchestrator, 'env', None)
        if getattr(env, 'cr', None) is None:
            return
        safe = {key: summary[key] for key in (
            'decision', 'reason', 'attempt', 'contract_valid', 'instruction_available',
            'findings_count', 'simulated','artifact_identity','artifact_review_state','reviewed_attempt','findings_source') if key in summary}
        from .review_diagnostics import structured_findings
        safe['findings'] = structured_findings(summary.get('findings',[]))
        original_count=len(safe['findings'])
        while len(json.dumps(safe))>6000 and safe['findings']:
            safe['findings'].pop()
        safe['findings_truncated']=len(safe['findings'])<original_count
        env['nexora.runtime_event'].sudo().create({
            'builder_session_id': session.id, 'runtime_type': 'generation_review',
            'event_type': 'generation.stage.completed',
            'message': json.dumps({'message': ('SIMULATED — ' if safe.get('simulated') else '') +
                                   'Supervisor review: ' + safe['reason'], 'review_result': safe}),
        })

    def __init__(self, orchestrator: Any):
        self.orchestrator = orchestrator
        env = getattr(orchestrator, 'env', None)
        self.state_manager = GenerationStateManager(env=env)
        
        # Dependency Injection: Instantiate EventBus and register subscribers here
        from odoo.addons.nexora_studio.services.generation.events.pipeline_event_bus import PipelineEventBus
        from odoo.addons.nexora_studio.services.generation.events.subscribers.logging_subscriber import LoggingSubscriber
        from odoo.addons.nexora_studio.services.generation.events.event_recorder import EventRecorder
        from odoo.addons.nexora_studio.services.generation.events.subscribers.telemetry_subscriber import TelemetrySubscriber
        from odoo.addons.nexora_studio.services.generation.events.subscribers.streaming_subscriber import StreamingSubscriber
        from odoo.addons.nexora_studio.services.generation.events.subscribers.progress_subscriber import ProgressSubscriber
        from odoo.addons.nexora_studio.services.generation.events.subscribers.plugin_subscriber import PluginSubscriber
        from odoo.addons.nexora_studio.services.generation.events.subscribers.deployment_subscriber import DeploymentSubscriber
        from odoo.addons.nexora_studio.services.generation.events.subscribers.agent_runtime_subscriber import AgentRuntimeSubscriber
        
        self.event_bus = PipelineEventBus()
        self.event_bus.subscribe(TelemetrySubscriber(), priority=10)
        self.event_bus.subscribe(LoggingSubscriber(EventRecorder(env=env)), priority=20)
        self.event_bus.subscribe(StreamingSubscriber(), priority=30)
        self.event_bus.subscribe(ProgressSubscriber(env=env), priority=40)
        self.event_bus.subscribe(PluginSubscriber(), priority=50)
        self.event_bus.subscribe(DeploymentSubscriber(), priority=60)
        self.event_bus.subscribe(AgentRuntimeSubscriber(), priority=70)
        
        self.pipeline = WebsiteGenerationPipeline(orchestrator, self.state_manager, self.event_bus)

    # ------------------------------------------------------------------
    # P0-03: Planner Blueprint Injection
    # ------------------------------------------------------------------
    def _inject_planner_blueprint(self, context: GenerationContext, session: Any) -> GenerationContext:
        """
        Phase 20A (P0-03): If a nexora.project_blueprint already exists for this Builder Session,
        load its content and merge it into the WebsiteGenerationArtifact so that the pipeline
        does not redundantly re-run planning from raw requirements.

        The Planner remains the canonical owner of blueprint generation.
        This coordinator only reads the existing output — it never writes to it.

        Merge strategy:
          - raw_input is preserved from the original requirement.
          - If blueprint provides domain/navigation/seo, they override the empty defaults.
          - The artifact is evolved immutably (frozen dataclass).

        If no blueprint is found or reading fails, the context is returned unchanged
        so that the pipeline falls back to its own planning engines.
        """
        try:
            env = getattr(self.orchestrator, 'env', None)
            if env is None:
                return context

            session_id = getattr(session, 'id', None)
            if not session_id:
                return context

            bp_model = env['nexora.project_blueprint'].sudo() if hasattr(env['nexora.project_blueprint'], 'sudo') else env['nexora.project_blueprint']
            blueprint = bp_model.search(
                [('builder_session_id', '=', session_id)],
                order='id desc',
                limit=1,
            )

            # Check planned requirements from project_planner_service as fallback/supplement
            planned_goals = []
            planned_features = []
            try:
                planner_svc = env.get('nexora.project_planner_service') if hasattr(env, 'get') else env['nexora.project_planner_service']
                if planner_svc is not None:
                    svc_inst = planner_svc.sudo() if hasattr(planner_svc, 'sudo') else planner_svc
                    if hasattr(svc_inst, 'get_session_requirements'):
                        planned_reqs = svc_inst.get_session_requirements(session_id)
                        if planned_reqs and isinstance(planned_reqs, dict):
                            req_pages = planned_reqs.get('required_pages')
                            if req_pages:
                                planned_goals = [p.strip() for p in str(req_pages).split(',') if p.strip()]
                            req_features = planned_reqs.get('features')
                            if req_features:
                                planned_features = [f.strip() for f in str(req_features).split(',') if f.strip()]
            except Exception as e:
                _logger.debug("P0-03: Could not read planned requirements fallback: %s", e)

            if not blueprint:
                _logger.debug(
                    "P0-03: No project blueprint found for session %s — checking planned goals fallback.",
                    session_id,
                )
                if planned_goals:
                    current_req = context.artifact.requirements
                    clean_goals = [g for g in (current_req.goals or planned_goals) if g]
                    from dataclasses import replace as dc_replace
                    updated_req = dc_replace(current_req, goals=clean_goals)
                    new_artifact = context.artifact.evolve(requirements=updated_req)
                    context = context.evolve(artifact=new_artifact)
                return context

            import json

            # Read structured fields from the DB blueprint
            design_system_raw = blueprint.design_system_json or '{}'
            try:
                design_system = json.loads(design_system_raw)
            except (ValueError, TypeError):
                design_system = {}

            pages_raw = blueprint.pages_json or '[]'
            try:
                pages = json.loads(pages_raw)
            except (ValueError, TypeError):
                pages = []

            # Extract domain from information_architecture (best-effort string parse)
            info_arch = blueprint.information_architecture or ''
            nav_structure = blueprint.navigation_structure or ''
            seo_requirements = blueprint.seo_requirements or ''

            # Build an enhanced branding dict from the design_system blueprint field
            branding_from_blueprint = {}
            if isinstance(design_system, dict):
                colors = design_system.get('colors', {})
                if isinstance(colors, dict) and colors:
                    branding_from_blueprint['colors'] = colors
                typography = design_system.get('typography', {})
                if isinstance(typography, dict) and typography:
                    branding_from_blueprint['typography'] = typography

            # Current requirement model from artifact
            current_req = context.artifact.requirements

            # Build a goals list from pages or planned requirements if none are currently set
            page_goals = [p.get('name', '') for p in pages if isinstance(p, dict) and p.get('name')]
            resolved_goals = [g for g in (current_req.goals or page_goals or planned_goals) if g]

            # Only override fields that are empty in the current artifact
            from dataclasses import replace as dc_replace
            updated_req = dc_replace(
                current_req,
                # Preserve raw_input — it is the source of truth for the session intent
                branding=current_req.branding or branding_from_blueprint,
                seo=current_req.seo or ({'requirements': seo_requirements} if seo_requirements else {}),
                goals=resolved_goals,
            )

            new_artifact = context.artifact.evolve(requirements=updated_req)

            # Attach blueprint metadata so engines can read it if needed
            new_metadata = dict(context.metadata)
            new_metadata['planner_blueprint_id'] = blueprint.id
            new_metadata['planner_blueprint_injected'] = True
            new_metadata['planner_blueprint_status'] = blueprint.status

            context = context.evolve(artifact=new_artifact, metadata=new_metadata)

            _logger.info(
                "P0-03: Planner blueprint (id=%s, status=%s) injected into GenerationContext %s with goals: %s",
                blueprint.id, blueprint.status, context.context_id, resolved_goals,
            )

        except Exception as exc:
            # Non-fatal: pipeline continues without blueprint injection
            _logger.warning(
                "P0-03: Failed to inject planner blueprint for session %s — continuing without it. Error: %s",
                getattr(session, 'id', 'unknown'), exc,
            )

        return context

    def _hydrate_from_workspace_snapshot(self, context: GenerationContext, session: Any) -> GenerationContext:
        """Restore generated state for a MUTATION run from the session-owned
        durable snapshot (``.nexora/workspace_meta.json``). Non-fatal."""
        import json
        import os
        workspace = getattr(session, 'workspace_id', None)
        workspace_path = getattr(workspace, 'workspace_path', None)
        if not workspace_path:
            return context
        snapshot_path = os.path.join(workspace_path, '.nexora', 'workspace_meta.json')
        if not os.path.isfile(snapshot_path):
            _logger.warning("MUTATION: no workspace snapshot at %s; re-materializing from canonical version only.", snapshot_path)
            return context
        try:
            with open(snapshot_path, 'r', encoding='utf-8') as fh:
                snapshot = json.load(fh)
            artifact = self.state_manager.hydrate_artifact_from_snapshot(context.artifact, snapshot)
            if artifact is context.artifact:
                _logger.warning("MUTATION: workspace snapshot at %s is not a generation snapshot.", snapshot_path)
                return context
            _logger.info("MUTATION: hydrated generated content/requirements from workspace snapshot (%d content pages).",
                         len(artifact.content.pages or {}))
            return context.evolve(artifact=artifact)
        except Exception as exc:
            _logger.warning("MUTATION: failed to hydrate from workspace snapshot: %s", exc)
            return context

    def start_generation(self, raw_requirements: str, session: Any, context_id: str, mode: str = 'FULL') -> GenerationContext:
        """Starts or resumes a generation job safely, implementing Phase 48.2 Supervisor Evaluator role."""
        from odoo.addons.nexora_studio.services.generation.events.events import GenerationStarted, GenerationCompleted, GenerationFailed
        from odoo.addons.nexora_studio.services.generation.core.generation_context import RequirementModel, SupervisorPrepareContract, SupervisorEvaluateContract, GenerationState
        from dataclasses import replace
        
        try:
            # 1. Initialize or Load Context
            context = self.state_manager.load_checkpoint(context_id)
            fresh_context = not context
            if not context:
                _logger.info(f"Coordinator: Creating new generation context for {context_id}")
                from odoo.addons.nexora_studio.services.generation.core.generation_context import WebsiteGenerationArtifact
                artifact = WebsiteGenerationArtifact()
                context = GenerationContext(context_id=context_id, artifact=artifact)
                new_reqs = replace(context.artifact.requirements, raw_input=raw_requirements)
                new_artifact = context.artifact.evolve(requirements=new_reqs)
                context = context.evolve(artifact=new_artifact)

                # Phase 50A: Load canonical architecture from existing BuilderWorkspaceVersion
                active_version = getattr(session, 'active_version_id', None)
                if active_version and active_version.layout_data:
                    try:
                        import json
                        layout_dict = json.loads(active_version.layout_data)
                        
                        last_pattern = layout_dict.pop('_meta_last_pattern', None)
                        new_gen_meta = dict(context.artifact.generation_metadata)
                        if last_pattern:
                            new_gen_meta['architecture_last_pattern'] = last_pattern
                            
                        new_arch = replace(context.artifact.architecture, component_hierarchy=layout_dict)
                        
                        if active_version.component_tree_data:
                            ct_dict = json.loads(active_version.component_tree_data)
                            editor_props = ct_dict.get('editor_props', {})
                            new_ct = replace(context.artifact.component_tree, editor_props=editor_props)
                            new_artifact = context.artifact.evolve(architecture=new_arch, component_tree=new_ct, generation_metadata=new_gen_meta)
                        else:
                            new_artifact = context.artifact.evolve(architecture=new_arch, generation_metadata=new_gen_meta)
                            
                        context = context.evolve(artifact=new_artifact)
                        _logger.info("Phase 50A: Loaded canonical component hierarchy and editor_props from active_version_id")
                    except Exception as e:
                        _logger.warning(f"Failed to load canonical architecture: {e}")

                self.state_manager.save_checkpoint(context)
            else:
                _logger.info(f"Coordinator: Resuming context {context_id}")
                if mode == 'FULL' and raw_requirements and context.artifact.requirements.raw_input != raw_requirements:
                    new_reqs = RequirementModel(raw_input=raw_requirements)
                    context = context.evolve(artifact=context.artifact.evolve(requirements=new_reqs))
                    self.state_manager.save_checkpoint(context)

            if mode == 'MUTATION':
                _logger.info(f"Coordinator: MUTATION mode - jumping to WORKSPACE_PREPARED")
                if fresh_context:
                    context = self._hydrate_from_workspace_snapshot(context, session)
                # Reload canonical architecture explicitly to pick up mutations
                active_version = getattr(session, 'active_version_id', None)
                if active_version and active_version.layout_data:
                    try:
                        import json
                        layout_dict = json.loads(active_version.layout_data)
                        last_pattern = layout_dict.pop('_meta_last_pattern', None)
                        new_gen_meta = dict(context.artifact.generation_metadata)
                        if last_pattern:
                            new_gen_meta['architecture_last_pattern'] = last_pattern
                        ct_dict = json.loads(active_version.component_tree_data or '{}')
                        editor_props = ct_dict.get('editor_props', {})
                        
                        from dataclasses import replace
                        new_arch = replace(context.artifact.architecture, component_hierarchy=layout_dict)
                        new_ct = replace(context.artifact.component_tree, editor_props=editor_props)
                        
                        evolve_kwargs = {'architecture': new_arch, 'component_tree': new_ct, 'generation_metadata': new_gen_meta}
                        if getattr(active_version, 'theme_data', None):
                            try:
                                t_dict = json.loads(active_version.theme_data)
                                if t_dict and isinstance(t_dict, dict) and context.artifact.theme:
                                    updated_theme = replace(
                                        context.artifact.theme,
                                        colors=t_dict.get('colors', context.artifact.theme.colors),
                                        font_heading=t_dict.get('font_heading', context.artifact.theme.font_heading),
                                        font_body=t_dict.get('font_body', context.artifact.theme.font_body),
                                    )
                                    evolve_kwargs['theme'] = updated_theme
                            except Exception as th_err:
                                _logger.warning("Failed to reload mutated theme into artifact: %s", th_err)
                                
                        new_artifact = context.artifact.evolve(**evolve_kwargs)
                        context = context.evolve(artifact=new_artifact, state=GenerationState.WORKSPACE_PREPARED)
                        self.state_manager.save_checkpoint(context)
                        _logger.info("Phase 50C & 53: Loaded mutated architecture and theme for partial regeneration.")
                    except Exception as e:
                        _logger.warning(f"Failed to load mutated architecture/theme: {e}")

            # P0-03: Inject planner blueprint if one exists for this session.
            context = self._inject_planner_blueprint(context, session)

            # Publish GenerationStarted
            self.event_bus.publish(GenerationStarted(
                session_id=str(getattr(session, 'id', context_id)),
                generation_id=context_id,
                correlation_id=context_id,
                current_state=context.state.name
            ))

            # 3. Create GenerationRuntime
            from odoo.addons.nexora_studio.services.generation.core.generation_runtime import GenerationRuntime
            workspace = getattr(session, 'workspace_id', None)
            workspace_path = getattr(workspace, 'workspace_path', None)
            if not workspace_path:
                raise RuntimeError('Generation requires a session-owned managed workspace.')
            
            runtime = GenerationRuntime(
                ai_provider_manager=self.orchestrator,
                workspace_path=workspace_path,
                event_bus=self.event_bus,
                state_manager=self.state_manager,
                session_id=str(getattr(session, 'id', context_id)),
                generation_id=context_id,
                initiated_by="system",
                env=getattr(self.orchestrator, 'env', None),
            )

            # PHASE 48.2: EXACT ATTEMPT SEMANTICS
            # Three evaluations remain the FULL budget. Never materialize a
            # correction when no evaluation remains to assess that artifact.
            MAX_PIPELINE_EXECUTIONS = 1 if mode in ('MANUAL', 'MUTATION') else 3
            
            if mode == 'MUTATION':
                prepare_contract = SupervisorPrepareContract(is_valid=True, instruction="MUTATION mode bypass", rejection_reason="")
            else:
                # PHASE 48.2: SUPERVISOR PREPARE
                # Runs for BOTH initial and manual executions unconditionally.
                prepare_payload = {
                    "raw_input": context.artifact.requirements.raw_input,
                    "project_context": context.metadata.get("planner_blueprint_status", ""),
                    "mode": mode
                }
                try:
                    import json
                    from odoo.addons.nexora_studio.services.generation.stages.json_utils import extract_and_parse_json_object
    
                    params = {
                        "json_mode": True,
                        "builder_session_id": getattr(session, 'id', 0),
                        "execution_role": "supervisor",
                    }
                    # Phase 49A.2: Role-differentiated model selection.
                    # Supervisor reads ai_supervisor_*_override; falls back to
                    # generic ai_*_override for backward compatibility.
                    ctx = self.orchestrator.env.context
                    sup_provider = ctx.get('ai_supervisor_provider_override') or ctx.get('ai_provider_override')
                    sup_model = ctx.get('ai_supervisor_model_override') or ctx.get('ai_model_override')
                    if sup_provider:
                        params['provider'] = sup_provider
                    if sup_model:
                        params['model'] = sup_model
    
                    params['system_prompt'] = (
                        "You are the Nexora Studio Supervisor. Your job is to validate incoming generation requirements. "
                        "You must return ONLY a raw JSON object with this exact schema and no markdown formatting: "
                        "{\"is_valid\": true|false, \"instruction\": \"your instructions\", \"rejection_reason\": \"\"}. "
                        "Do NOT generate any website code. ONLY return the JSON object."
                    )
    
                    prepare_resp_raw = self.orchestrator.route_request(
                        task_type="supervisor_prepare",
                        prompt=json.dumps(prepare_payload, default=str),
                        parameters=params
                    )
                    resp_text = prepare_resp_raw.get('response', '{}')
                    prepare_data, parse_err, _ = extract_and_parse_json_object(
                        resp_text,
                        finish_reason=prepare_resp_raw.get('finish_reason'),
                    )
                    if prepare_data is None or type(prepare_data.get('is_valid')) is not bool:
                        _logger.error("Supervisor PREPARE returned an invalid contract")
                        prepare_data = {"is_valid": False, "rejection_reason": "Invalid JSON response"}
                    if any(not isinstance(prepare_data.get(key,''),str) or len(prepare_data.get(key,''))>limit
                           for key,limit in (('instruction',1500),('rejection_reason',300))):
                        raise ValueError('Preparation fields exceed the bounded contract')
                    
                    valid_keys = {'is_valid', 'instruction', 'rejection_reason'}
                    filtered_data = {k: v for k, v in prepare_data.items() if k in valid_keys}
                    prepare_contract = SupervisorPrepareContract(**filtered_data)
                except Exception as e:
                    _logger.error("Supervisor PREPARE failed")
                    prepare_contract = SupervisorPrepareContract(is_valid=False, rejection_reason='Supervisor preparation failed')
                
            if not prepare_contract.is_valid:
                summary = {'decision':'failed','reason':'prepare_rejected','attempt':0,
                    'contract_valid':False,'simulated':bool(self.orchestrator.env.context.get('nexora_review_simulated')),
                    'artifact_review_state':'unevaluated','reviewed_attempt':0,'findings':[]}
                self._record_supervisor_review(session,summary)
                return context.evolve(state=GenerationState.FAILED,metadata={**context.metadata,
                    'supervisor_accepted':False,'supervisor_review':summary,
                    'pipeline_error':'Supervisor preparation did not validate the requirements'})
                
            if prepare_contract.instruction:
                new_req = replace(context.artifact.requirements, current_supervisor_instruction=prepare_contract.instruction)
                context = context.evolve(artifact=context.artifact.evolve(requirements=new_req))

            completed_context = context
            supervisor_accepted = False
            review_error = 'Supervisor acceptance was not obtained.'
            review_summary = {'decision':'failed', 'reason':'review_unavailable', 'attempt':0,
                              'contract_valid':False, 'instruction_available':False, 'findings_count':0,
                              'simulated':bool(self.orchestrator.env.context.get('nexora_review_simulated'))}
            
            # PHASE 48.2: SUPERVISOR EVALUATE LOOP
            for execution in range(1, MAX_PIPELINE_EXECUTIONS + 1):
                _logger.info(f"Coordinator Pipeline Execution: {execution} of {MAX_PIPELINE_EXECUTIONS}")
                
                # Execute exactly ONE pipeline run
                completed_context = self.pipeline.run(context, runtime)
                
                # If pipeline failed natively, restore checkpoint and stop
                if completed_context.state.name == "FAILED":
                    _logger.error("Pipeline validation failed; retaining the unapproved artifact.")
                    if mode != 'MUTATION':
                        from .review_diagnostics import artifact_identity,deterministic_findings
                        findings=deterministic_findings(completed_context.artifact)
                        review_summary.update(decision='failed',reason='pipeline_validation_failed',attempt=execution,
                            findings=findings,findings_count=len(findings),findings_source='deterministic_validation',artifact_identity=artifact_identity(completed_context.artifact),
                            artifact_review_state='unevaluated',reviewed_attempt=0)
                        self._record_supervisor_review(session,review_summary)
                        return completed_context.evolve(metadata={**completed_context.metadata,
                            'supervisor_accepted':False,'supervisor_review':dict(review_summary),
                            'pipeline_error':'Pipeline validation failed before Supervisor acceptance.'})
                    return completed_context
                    
                # Save successful pipeline artifact as the new canonical checkpoint
                self.state_manager.save_checkpoint(completed_context)
                
                # Deterministic rematerialization performs no Supervisor review.
                if mode == 'MUTATION':
                    break

                if mode == 'MANUAL':
                    # MANUAL historically had no EVALUATE allocation. Do not
                    # add a paid call while making its missing approval explicit.
                    from .review_diagnostics import artifact_identity
                    review_summary.update(reason='budget_exhausted',attempt=execution,
                        artifact_identity=artifact_identity(completed_context.artifact),
                        artifact_review_state='unevaluated',reviewed_attempt=0,findings=[])
                    self._record_supervisor_review(session,review_summary)
                    break

                # Evaluate via Supervisor
                evidence = completed_context.get_supervisor_evidence()
                review_summary.update(artifact_identity=evidence['artifact_identity'],
                    artifact_review_state='unevaluated',reviewed_attempt=0,findings=[],findings_count=0,findings_source='unavailable')
                try:
                    from odoo.addons.nexora_studio.services.generation.stages.json_utils import extract_and_parse_json_object
                    params = {
                        "builder_session_id": getattr(session, 'id', 0),
                        "execution_role": "supervisor",
                        "json_mode": True,
                        "system_prompt": (
                            'You are the Nexora Studio Supervisor. Evaluate the supplied evidence against '
                            'the original requirements. Return ONLY a JSON object with this exact schema: '
                            '{"satisfies_requirements": true|false, "findings": [{"requirement_code":"layout",'
                            '"page":"/","section":"Hero","correction":"short action",'
                            '"observed_result":"failed"}], '
                            '"improvement_instruction": "specific correction, or empty when accepted"}. '
                            'Set satisfies_requirements to true only when the evidence proves acceptance. '
                            'Do not return website code or an alternative response schema.'
                        ),
                    }
                    from .review_diagnostics import ACTIONS, structured_findings
                    params['system_prompt'] += (' Findings: at most 20, correction at most 240 characters. '
                        'Use only requirement codes '+', '.join(ACTIONS)+'. '
                        'Target actual page paths and section types; observed_result is passed, failed, missing, mismatched or unverified. '
                        'Never include personal data, secrets, submitted enquiries or prompt text in findings.')
                    # Phase 49A.2: Role-differentiated Supervisor EVALUATE.
                    ctx = self.orchestrator.env.context
                    sup_provider = ctx.get('ai_supervisor_provider_override') or ctx.get('ai_provider_override')
                    sup_model = ctx.get('ai_supervisor_model_override') or ctx.get('ai_model_override')
                    if sup_provider:
                        params['provider'] = sup_provider
                    if sup_model:
                        params['model'] = sup_model

                    eval_resp_raw = self.orchestrator.route_request(
                        task_type="supervisor_evaluate",
                        prompt=json.dumps(evidence, default=str),
                        parameters=params
                    )
                    resp_text = eval_resp_raw.get('response', '{}')
                    eval_data, _, _ = extract_and_parse_json_object(
                        resp_text,
                        finish_reason=eval_resp_raw.get('finish_reason'),
                    )
                    if eval_data is None or type(eval_data.get('satisfies_requirements')) is not bool:
                        raise ValueError('Supervisor evaluation requires an explicit boolean acceptance decision')
                    if not isinstance(eval_data.get('improvement_instruction') or '', str):
                        raise ValueError('Invalid improvement instruction')
                    if not isinstance(eval_data.get('findings', []), list):
                        raise ValueError('Invalid findings')
                    eval_data['findings'] = structured_findings(eval_data.get('findings',[]),completed_context.artifact.content.pages)
                    if len(eval_data.get('improvement_instruction') or '') > 1500:
                        raise ValueError('Instruction exceeds the bounded review contract')
                    if eval_data['satisfies_requirements'] is False and (eval_data.get('improvement_instruction') or '').strip() and not eval_data['findings']:
                        raise ValueError('A correction requires a structured requirement and target')
                        
                    valid_eval_keys = {'satisfies_requirements', 'findings', 'improvement_instruction'}
                    filtered_eval = {k: v for k, v in eval_data.items() if k in valid_eval_keys}
                    eval_contract = SupervisorEvaluateContract(**filtered_eval)
                    # Findings are acceptance-criterion observations. Optional
                    # native reviewer gaps live separately in coverage evidence.
                    # Retain the sanitized findings even when the summary is
                    # inconsistent; never manufacture a correction or approval.
                    review_summary.update(findings=list(eval_contract.findings),
                        findings_count=len(eval_contract.findings), findings_source='supervisor',
                        instruction_available=bool((eval_contract.improvement_instruction or '').strip()))
                    if eval_contract.satisfies_requirements and (
                        any(item['observed_result'] != 'passed' for item in eval_contract.findings) or
                        (eval_contract.improvement_instruction or '').strip()
                    ):
                        raise ValueError('Positive summary contradicts structured findings or correction')
                    checks = evidence.get('observable_requirements')
                    if not isinstance(checks, dict) or type(checks.get('passed')) is not bool or not isinstance(checks.get('checks'), list):
                        raise ValueError('Required observable evidence is missing or malformed')
                    if any(not isinstance(item, dict) or not isinstance(item.get('code'), str) or
                           item['code'] not in ACTIONS or type(item.get('passed')) is not bool
                           for item in checks['checks']):
                        raise ValueError('Invalid required observable result')
                    if checks['passed'] is not all(item['passed'] is True for item in checks['checks']):
                        raise ValueError('Observable summary contradicts required results')
                    accepted = eval_contract.satisfies_requirements and checks['passed'] is True
                    review_summary.update(decision='accepted' if accepted else 'rejected',
                        reason='accepted' if accepted else ('observable_requirements_failed' if eval_contract.satisfies_requirements else
                            ('rejected_actionable' if (eval_contract.improvement_instruction or '').strip() else 'rejected_no_instruction')),
                        attempt=execution, contract_valid=True,
                        instruction_available=bool((eval_contract.improvement_instruction or '').strip()),
                        findings_count=len(eval_contract.findings or []),findings=list(eval_contract.findings),findings_source='supervisor',
                        artifact_review_state='reviewed_accepted' if accepted else 'reviewed_rejected',reviewed_attempt=execution)
                    self._record_supervisor_review(session, review_summary)
                    completed_context=completed_context.evolve(metadata={**completed_context.metadata,
                        'supervisor_accepted':accepted,'supervisor_review':dict(review_summary)})
                    self.state_manager.save_checkpoint(completed_context)
                except Exception as e:
                    _logger.error("Supervisor EVALUATE failed closed")
                    review_error = 'Supervisor evaluation failed; acceptance is unverified.'
                    review_summary.update(decision='failed', reason='invalid_contract' if isinstance(e,ValueError) else 'evaluation_exception',
                                          attempt=execution, contract_valid=False)
                    self._record_supervisor_review(session, review_summary)
                    break
                    
                if accepted:
                    _logger.info("Supervisor ACCEPTED artifact.")
                    supervisor_accepted = True
                    break
                    
                if not (eval_contract.improvement_instruction or '').strip():
                    _logger.warning("Supervisor requested improvement but provided no instruction.")
                    review_error = 'Supervisor did not accept the artifact and supplied no improvement instruction.'
                    break

                if execution == MAX_PIPELINE_EXECUTIONS:
                    review_error = 'Supervisor evaluation budget exhausted; latest reviewed artifact retained.'
                    review_summary.update(decision='failed',reason='budget_exhausted')
                    self._record_supervisor_review(session,review_summary)
                    break

                # Inject instruction for next iteration and reset state to PENDING
                new_req = replace(completed_context.artifact.requirements, 
                                  current_supervisor_instruction=eval_contract.improvement_instruction,
                                  supervisor_findings=tuple(eval_contract.findings))
                context = completed_context.evolve(
                    artifact=completed_context.artifact.evolve(requirements=new_req),
                    state=GenerationState.PENDING,
                    metadata={**completed_context.metadata,'supervisor_accepted':False,'supervisor_review':None}
                )
                _logger.info(f"Supervisor injected improvement instruction for execution {execution+1}")

            if mode != 'MUTATION' and completed_context.state.name=='COMPLETED':
                # The materialization checkpoint retains its actual review
                # verdict even though terminal FAILED is not a resume boundary.
                completed_context=completed_context.evolve(metadata={**completed_context.metadata,
                    'supervisor_accepted':supervisor_accepted,'supervisor_review':dict(review_summary)})
                self.state_manager.save_checkpoint(completed_context)

            # A materialized pipeline is not proof of Supervisor acceptance.
            # Keep the artifact for diagnosis, but never publish final success
            # for rejected, malformed, unavailable or exhausted review.
            if completed_context.state.name == 'COMPLETED' and mode != 'MUTATION' and not supervisor_accepted:
                failed_context = completed_context.evolve(
                    state=GenerationState.FAILED,
                    metadata={**completed_context.metadata, 'pipeline_error': review_error,
                              'supervisor_accepted': False, 'supervisor_review':dict(review_summary)},
                )
                self.state_manager.save_checkpoint(failed_context)
                self.event_bus.publish(GenerationFailed(
                    session_id=str(getattr(session, 'id', context_id)),
                    generation_id=context_id, correlation_id=context_id,
                    current_state='FAILED', error=review_error,
                ))
                return failed_context
            completed_context = completed_context.evolve(metadata={
                **completed_context.metadata,
                'supervisor_accepted': supervisor_accepted if mode != 'MUTATION' else None,
                'supervisor_review':dict(review_summary) if mode != 'MUTATION' else None,
            })

            # Publish final completion event
            if completed_context.state.name == "COMPLETED" and mode != 'MUTATION':
                self.event_bus.publish(GenerationCompleted(
                    session_id=str(getattr(session, 'id', context_id)),
                    generation_id=context_id,
                    correlation_id=context_id,
                    current_state=completed_context.state.name
                ))
            
            return completed_context

        except Exception as e:
            _logger.error(f"Coordinator trapped fatal pipeline error: {e}", exc_info=True)
            self.event_bus.publish(GenerationFailed(
                session_id=str(getattr(session, 'id', context_id)),
                generation_id=context_id,
                correlation_id=context_id,
                current_state="FAILED",
                error=str(e)
            ))
            if 'context' in locals() and context:
                failed_ctx = self.state_manager.cancel(context)
                failed_ctx = failed_ctx.evolve(metadata={**failed_ctx.metadata, 'pipeline_error': str(e)})
                raise e
            raise e
