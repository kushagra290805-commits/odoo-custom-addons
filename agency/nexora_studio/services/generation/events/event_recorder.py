import logging
import json
from dataclasses import asdict
from typing import Any
from odoo.addons.nexora_studio.services.generation.events.events import PipelineEvent

_logger = logging.getLogger(__name__)

class EventRecorder:
    """
    Persists structured event logs for auditing, future event replay,
    and debugging history. Subscribers remain independent of this recorder.
    """
    def __init__(self, env: Any = None):
        self.env = env
        
    def record(self, event: PipelineEvent) -> None:
        """Record the event in a structured format."""
        try:
            event_dict = asdict(event)
            if self.env is not None and self.env.context.get('nexora_review_simulated') is True:
                event_dict.setdefault('metadata',{})['simulated'] = True
            # Remove complex artifact references for basic logging
            if 'artifact_ref' in event_dict:
                event_dict.pop('artifact_ref', None)
                
            payload = json.dumps(event_dict, default=str)
            
            # Simple logging forwarder for now, ready for Odoo DB persistence
            _logger.info(f"[EventRecorder] {event.event_category} | {event.event_type} | {event.correlation_id}: {payload}")
            
            if self.env is not None:
                self._record_progress_observation(event)
                
        except Exception as e:
            _logger.error(f"Failed to record event {getattr(event, 'event_type', 'Unknown')}: {e}")

    def _record_progress_observation(self, event):
        """Commit observations only, never the pipeline's business transaction.

        The parent session must already be committed. No reference to a new
        workspace/job, artifact payload, provider data or error text crosses
        this boundary. Final success stays in the caller's transaction.
        """
        import re
        from datetime import datetime, timezone
        from odoo.api import Environment

        mapping = {'GenerationStarted': 'generation.started',
                   'EngineStarted': 'generation.stage.started',
                   'EngineCompleted': 'generation.stage.completed',
                   'EngineFailed': 'generation.stage.failed'}
        kind = mapping.get(event.event_type)
        if not kind or not str(event.session_id).isdigit():
            return
        identifiers = (str(event.generation_id), str(event.correlation_id))
        if not all(re.fullmatch(r'[A-Za-z0-9_-]{1,128}', v) for v in identifiers):
            return
        stage = str(getattr(event, 'engine_name', '') or event.current_state)[:100]
        if not re.fullmatch(r'[A-Za-z0-9_ -]{1,100}', stage):
            return
        simulated = event.metadata.get('simulated') is True or self.env.context.get('nexora_review_simulated') is True
        label = 'SIMULATED' if simulated else 'Observed'
        observation = {
            'message': f'{label} {event.event_type}: {stage}. Business transaction pending.',
            'generation_id': identifiers[0], 'correlation_id': identifiers[1],
            'stage': stage, 'observation': event.event_type,
            'business_commit_confirmed': False, 'simulated': simulated,
        }
        # Separate short transaction: committed progress can survive rollback
        # as an observation without advancing canonical session/version state.
        with self.env.registry.cursor() as cr:
            cr.execute("SET LOCAL lock_timeout = '500ms'")
            env = Environment(cr, self.env.uid, dict(self.env.context))
            session = env['nexora.builder_session'].sudo().browse(int(event.session_id)).exists()
            if not session:
                return
            env['nexora.runtime_event'].sudo().create({
                'builder_session_id': session.id, 'runtime_type': 'generation_progress',
                'event_type': kind,
                'timestamp': datetime.fromtimestamp(event.timestamp, timezone.utc).replace(tzinfo=None),
                'message': json.dumps(observation),
            })
