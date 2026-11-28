# -*- coding: utf-8 -*-
"""
Builder Session Service — the single orchestration layer of Nexora Studio.

Coordinates the complete developer workflow:
  - Workspace lifecycle
  - Runtime lifecycle
  - Preview lifecycle
  - Git lifecycle
  - AI Provider Manager integration
  - Context Builder / Patch Engine integration
  - Generation pipeline execution
  - AI Review pipeline execution
  - Session state machine
  - Progress tracking
  - Runtime Event integration

No provider-specific logic. All AI requests go through AIProviderManager.
"""
from odoo import models, api, fields, _
from odoo.exceptions import ValidationError, UserError
from ..models.runtime_event_constants import RuntimeEvents
import logging
import os
import shutil
import psycopg2

_logger = logging.getLogger(__name__)


class _CanonicalArtifactSaveError(Exception):
    """Safe failure classification; never retains the original exception text."""
    def __init__(self, previous_id, phase, can_report=True):
        super().__init__('Canonical artifact persistence failed.')
        self.previous_id = previous_id
        self.phase = phase
        self.can_report = can_report

# ── Valid state transitions ──────────────────────────────────────
_TRANSITIONS = {
    'draft':            ['preparing', 'cancelled'],
    'preparing':        ['generating', 'failed', 'cancelled'],
    'generating':       ['ai_reviewing', 'completed', 'failed', 'cancelled'],
    'ai_reviewing':     ['developer_review', 'generating', 'failed', 'cancelled'],
    'developer_review': ['running', 'generating', 'approved', 'failed', 'cancelled'],
    'running':          ['testing', 'developer_review', 'generating', 'failed', 'cancelled'],
    'testing':          ['qa', 'developer_review', 'failed', 'cancelled'],
    'qa':               ['client_review', 'developer_review', 'failed', 'cancelled'],
    'client_review':    ['approved', 'developer_review', 'failed', 'cancelled'],
    'approved':         ['deploying', 'cancelled'],
    'deploying':        ['completed', 'failed'],
    'completed':        ['preparing', 'generating', 'failed'],
    'failed':           ['draft', 'preparing', 'generating'],
    'cancelled':        ['draft'],
}


def _composition_summary(metadata):
    """Phase 47.29: concise operator-facing composition summary built from
    the generation pipeline's EXISTING result metadata (the 47.26+
    composition manifest, deterministic percentages, fallback and asset
    evidence). Pure function over dicts; bounded; returns a short
    human-readable text surfaced through the EXISTING runtime-event
    timeline (no new model, no schema change)."""
    try:
        manifest = (metadata or {}).get('composition_manifest') or {}
        lines = []
        pattern = manifest.get('pattern')
        if pattern:
            lines.append('Page pattern: %s' % pattern)
        for path, sections in sorted((manifest.get('pages') or {}).items()):
            if not isinstance(sections, list):
                continue
            parts = []
            for rec in sections[:12]:
                if not isinstance(rec, dict):
                    continue
                mode = rec.get('mode') or '?'
                comp = rec.get('component') or rec.get('type') or ''
                parts.append('%s(%s)' % (comp, mode))
            lines.append('%s: %s' % (path or '/', ', '.join(parts) or '(none)'))
        pct = (metadata or {}).get('deterministic_composition_pct')
        if pct is not None:
            lines.append('Deterministic composition: %s%%' % pct)
        for mode in ('llm', 'hybrid', 'fallback'):
            value = (metadata or {}).get('%s_composition_pct' % mode)
            if value is not None:
                lines.append('%s composition: %s%%' % (mode.capitalize(), value))
        fallback_count = (metadata or {}).get('code_fallback_count')
        if fallback_count:
            lines.append('Section fallbacks: %s' % fallback_count)
        skipped = (metadata or {}).get('skipped_sections')
        if skipped:
            lines.append('Skipped sections: %s' % ', '.join(map(str, skipped[:6])))
        stock_photos = (metadata or {}).get('stock_images') or {}
        photos = stock_photos.get('photos') if isinstance(stock_photos, dict) else None
        if photos:
            roles = sorted({str(p.get('role')) for p in photos
                            if isinstance(p, dict)})
            lines.append('Stock imagery: %s photo(s) across %s' % (
                len(photos), ', '.join(roles)))
        content_fallback = (metadata or {}).get('content_fallback_reason')
        if content_fallback:
            lines.append('Content fallback: %s' % content_fallback)
        structured = (metadata or {}).get('content_structured_items')
        if structured:
            lines.append('Structured content items: %s' % structured)
        text = '\n'.join(lines)
        return text[:4000] if text else 'Generation completed.'
    except Exception:
        return 'Generation completed.'


class BuilderSessionService(models.AbstractModel):
    _name = 'nexora.builder_session_service'
    _description = 'Builder Session Orchestrator'

    # =================================================================
    # SESSION LIFECYCLE
    # =================================================================

    @api.model
    def create_session(self, vals):
        """Create a new Builder Session and initialize capability discovery."""
        session = self.env['nexora.builder_session'].create(vals)
        self._emit_event(session, RuntimeEvents.SESSION_CREATED, 'Builder Session created and initialized.')
        try:
            with self.env.cr.savepoint():
                self.env['nexora.runtime_service'].discover_runtimes(session)
        except Exception as e:
            _logger.warning('Error during runtime discovery on session create: %s', e)
        return session

    @api.model
    def transition_state(self, session, new_state, reason=''):
        """
        Transition session to a new state with validation.
        Persists every transition via RuntimeEvent.
        """
        old_state = session.status
        allowed = _TRANSITIONS.get(old_state, [])
        if new_state not in allowed:
            raise ValidationError(_(
                'Invalid state transition: %s -> %s. Allowed: %s'
            ) % (old_state, new_state, ', '.join(allowed)))

        session.status = new_state
        session.last_activity = fields.Datetime.now()

        self._emit_event(
            session, RuntimeEvents.SESSION_STATE_CHANGED,
            f'State: {old_state} -> {new_state}. {reason}'.strip(),
        )
        _logger.info(
            'Session %s: %s -> %s %s',
            session.session_uuid, old_state, new_state, reason,
        )
        return True

    # =================================================================
    # WORKSPACE MANAGEMENT
    # =================================================================

    @api.model
    def create_workspace(self, session, workspace_vals=None):
        """Create and link a workspace to the session."""
        if session.workspace_id:
            raise ValidationError(_('Session already has a workspace.'))

        ws_vals = workspace_vals or {}
        ws_vals.setdefault('name', f'{session.name} Workspace')

        if session.target_workspace_path:
            ws_vals['workspace_path'] = session.target_workspace_path
            ws_vals['initialized_at'] = fields.Datetime.now()
            ws_vals['status'] = 'ready'
            ws_vals['health'] = 'healthy'

        workspace = self.env['nexora.workspace'].create(ws_vals)
        session.workspace_id = workspace.id

        if not workspace.initialized_at:
            workspace.action_initialize_workspace()

        self._emit_event(
            session, RuntimeEvents.WORKSPACE_CREATED,
            f'Workspace created: {workspace.workspace_path}',
        )
        return workspace

    @api.model
    def _lock_generation_session(self, session):
        """Acquire the existing session row before starting synchronous generation."""
        try:
            with self.env.cr.savepoint():
                self.env.cr.execute(
                    # Still excludes concurrent generation/update/delete, but
                    # permits FK KEY SHARE checks by committed observations.
                    # Generation never changes the session's identifying keys.
                    'SELECT id FROM nexora_builder_session WHERE id = %s FOR NO KEY UPDATE NOWAIT',
                    (session.id,),
                )
        except Exception as exc:
            raise ValidationError(_(
                'Generation is already running for this session.'
            )) from exc

        locked_session = self.env['nexora.builder_session'].browse(session.id)
        locked_session.invalidate_recordset()
        if locked_session.status in ('preparing', 'generating', 'ai_reviewing'):
            raise ValidationError(_('Generation is already running for this session.'))
        return locked_session

    @api.model
    def _ensure_generation_workspace(self, session):
        """Create or validate the session-owned workspace before coordinator startup."""
        workspace = session.workspace_id
        if not workspace:
            workspace = self.create_workspace(session)
        elif not workspace.workspace_path or not os.path.isdir(workspace.workspace_path):
            workspace.action_initialize_workspace()
        else:
            self.open_workspace(session)

        if not workspace.workspace_path or not os.path.isdir(workspace.workspace_path):
            raise ValidationError(_('Session workspace is not a valid managed directory.'))
        return workspace

    @api.model
    def open_workspace(self, session):
        """Open an existing workspace — verify and refresh health."""
        ws = self._require_workspace(session)
        ws_service = self.env['nexora.workspace_service']
        health = ws_service.get_workspace_health(ws)
        if health == 'missing':
            raise ValidationError(_('Workspace directory is missing on disk.'))
        ws.health = 'healthy' if health == 'valid' else 'partial'
        self._emit_event(session, RuntimeEvents.WORKSPACE_OPENED, f'Workspace opened: {ws.workspace_path}')
        return ws

    @api.model
    def archive_workspace(self, session):
        """Archive workspace — create a tarball snapshot and mark archived."""
        ws = self._require_workspace(session)
        ws_path = ws.workspace_path
        if not ws_path or not os.path.isdir(ws_path):
            raise ValidationError(_('Workspace directory does not exist.'))

        archive_dir = os.path.join(os.path.dirname(ws_path), '_archives')
        os.makedirs(archive_dir, exist_ok=True)
        archive_name = f'{ws.workspace_slug or ws.workspace_uuid}_{fields.Datetime.now().strftime("%Y%m%d_%H%M%S")}'
        archive_path = shutil.make_archive(
            os.path.join(archive_dir, archive_name), 'zip', ws_path
        )
        ws.status = 'archived'
        self._emit_event(session, RuntimeEvents.WORKSPACE_ARCHIVED, f'Workspace archived to {archive_path}')
        return archive_path

    @api.model
    def clone_workspace(self, session, source_session):
        """Clone workspace from another session."""
        source_ws = self._require_workspace(source_session)
        if not source_ws.workspace_path or not os.path.isdir(source_ws.workspace_path):
            raise ValidationError(_('Source workspace directory does not exist.'))

        ws_service = self.env['nexora.workspace_service']
        root_path = ws_service._get_workspace_root()
        new_slug = f'{session.session_uuid[:8]}_clone'
        new_path = str(root_path / new_slug)

        shutil.copytree(source_ws.workspace_path, new_path)

        new_ws = self.env['nexora.workspace'].create({
            'name': f'{session.name} Workspace (Clone)',
            'workspace_path': new_path,
            'workspace_slug': new_slug,
            'status': 'ready',
            'health': 'healthy',
            'initialized_at': fields.Datetime.now(),
        })
        session.workspace_id = new_ws.id
        self._emit_event(session, RuntimeEvents.WORKSPACE_CLONED, f'Workspace cloned from session {source_session.session_uuid}')
        return new_ws

    @api.model
    def restore_workspace(self, session, archive_path):
        """Restore workspace from an archive."""
        if not os.path.isfile(archive_path):
            raise ValidationError(_(f'Archive not found: {archive_path}'))

        ws = self._require_workspace(session)
        ws_path = ws.workspace_path
        if ws_path and os.path.isdir(ws_path):
            shutil.rmtree(ws_path)

        shutil.unpack_archive(archive_path, ws_path)
        ws.status = 'ready'
        ws.health = 'healthy'
        self._emit_event(session, RuntimeEvents.WORKSPACE_RESTORED, f'Workspace restored from {archive_path}')
        return ws

    @api.model
    def cleanup_workspace(self, session):
        """Remove temporary files from workspace (node_modules, .next, cache, temp)."""
        ws = self._require_workspace(session)
        ws_path = ws.workspace_path
        if not ws_path or not os.path.isdir(ws_path):
            return False

        cleanup_dirs = ['node_modules', '.next', 'dist', '.cache']
        removed = []
        for d in cleanup_dirs:
            target = os.path.join(ws_path, d)
            if os.path.isdir(target):
                shutil.rmtree(target, ignore_errors=True)
                removed.append(d)

        # Clean temp and cache subdirs
        for subdir in ['temp', 'cache']:
            target = os.path.join(ws_path, subdir)
            if os.path.isdir(target):
                for item in os.listdir(target):
                    item_path = os.path.join(target, item)
                    if os.path.isfile(item_path):
                        os.remove(item_path)
                    elif os.path.isdir(item_path):
                        shutil.rmtree(item_path, ignore_errors=True)
                removed.append(f'{subdir}/*')

        self._emit_event(session, RuntimeEvents.WORKSPACE_CLEANED, f'Cleaned: {", ".join(removed) or "nothing to clean"}')
        return removed

    # =================================================================
    # RUNTIME MANAGEMENT
    # =================================================================

    @api.model
    def validate_runtime(self, session):
        """Validate that configuration is locked before starting runtimes."""
        if not session.builder_configuration_id:
            raise ValidationError(_('Builder Session must have a Builder Configuration.'))
        if session.builder_configuration_id.status == 'draft':
            if hasattr(session.builder_configuration_id, 'action_lock_configuration'):
                session.builder_configuration_id.action_lock_configuration()
            elif hasattr(session.builder_configuration_id, 'write'):
                session.builder_configuration_id.write({'status': 'locked'})
            else:
                raise ValidationError(_('Builder Configuration must be locked before starting.'))
        return True

    @api.model
    def start_session(self, session):
        """Start all runtimes in topological dependency order."""
        self.validate_runtime(session)

        session.runtime_state = 'starting'
        session.runtime_started_at = fields.Datetime.now()
        self._emit_event(session, RuntimeEvents.SESSION_STATE_CHANGED, 'Initiating topological startup of Builder Session.')

        runtime_service = self.env['nexora.runtime_service']
        runtimes = runtime_service.discover_runtimes(session)
        order = runtime_service.build_dependency_graph()

        sorted_runtimes = sorted(
            runtimes,
            key=lambda r: order.index(r.runtime_type) if r.runtime_type in order else 999,
        )

        for idx, runtime in enumerate(sorted_runtimes):
            runtime.status = 'starting'
            self._emit_event(session, RuntimeEvents.RUNTIME_STARTED, f'Starting runtime: {runtime.runtime_type}', runtime=runtime)
            try:
                runtime_service._dispatch_runtime(runtime, 'start_runtime_instance')
                runtime.status = 'running'
                runtime.health = 'healthy'
                runtime.started_at = fields.Datetime.now()
                runtime.last_activity = fields.Datetime.now()
                self._emit_event(session, RuntimeEvents.RUNTIME_STARTED, f'Runtime {runtime.runtime_type} started.', runtime=runtime)
            except Exception as e:
                runtime.status = 'error'
                runtime.health = 'critical'
                _logger.error('Failed to start runtime %s: %s', runtime.runtime_type, e)
                self._emit_event(session, RuntimeEvents.RUNTIME_CRASHED, f'Runtime {runtime.runtime_type} failed: {e}', runtime=runtime)

                for aborted in sorted_runtimes[idx + 1:]:
                    aborted.status = 'stopped'
                    aborted.health = 'unknown'
                    self._emit_event(session, RuntimeEvents.RUNTIME_STOPPED, f'Aborted startup of {aborted.runtime_type}.', runtime=aborted)

                session.runtime_errors = str(e)
                self._update_session_health_and_state(session)
                return f'Session started with errors: {session.runtime_health}'

        self._update_session_health_and_state(session)
        self._emit_event(session, RuntimeEvents.RUNTIME_HEALTH_CHECK, 'All runtimes started successfully.')
        _logger.info('Session %s started successfully.', session.session_uuid)
        return 'Session started successfully.'

    @api.model
    def stop_session(self, session, report_stop=False):
        """Stop all runtimes in reverse topological order."""
        if session.runtime_state not in ['running', 'busy', 'error', 'starting']:
            if report_stop:
                return self.normalize_stop_report(session.id, None)
            return 'Session is not currently active.'

        stop_failed = False
        session.runtime_state = 'stopping'
        self._emit_event(session, RuntimeEvents.SESSION_STATE_CHANGED, 'Initiating reverse topological shutdown.')

        runtime_service = self.env['nexora.runtime_service']
        runtimes = self.env['nexora.runtime'].search([('builder_session_id', '=', session.id)])
        order = runtime_service.build_dependency_graph()

        sorted_runtimes = sorted(
            runtimes,
            key=lambda r: order.index(r.runtime_type) if r.runtime_type in order else -1,
            reverse=True,
        )

        for runtime in sorted_runtimes:
            if runtime.status == 'stopped' and runtime.process_id == 0:
                continue
            runtime.status = 'stopping'
            self._emit_event(session, RuntimeEvents.RUNTIME_STOPPED, f'Stopping runtime: {runtime.runtime_type}', runtime=runtime)
            try:
                with self.env.cr.savepoint():
                    runtime_service._dispatch_runtime(runtime, 'stop_runtime_instance')
                runtime.status = 'stopped'
                runtime.stopped_at = fields.Datetime.now()
                runtime.last_activity = fields.Datetime.now()
                self._emit_event(session, RuntimeEvents.RUNTIME_STOPPED, f'Runtime {runtime.runtime_type} stopped.', runtime=runtime)
            except Exception as e:
                stop_failed = True
                runtime.status = 'stopped'
                runtime.last_activity = fields.Datetime.now()
                _logger.error('Error stopping runtime %s: %s', runtime.runtime_type, e)
                self._emit_event(session, RuntimeEvents.RUNTIME_CRASHED, f'Error stopping {runtime.runtime_type}: {e}', runtime=runtime)

        session.runtime_state = 'stopped'
        session.runtime_stopped_at = fields.Datetime.now()
        session.runtime_last_activity = fields.Datetime.now()
        self._emit_event(session, RuntimeEvents.RUNTIME_STOPPED, 'Builder Session stopped.')
        _logger.info('Session %s stopped.', session.session_uuid)
        if report_stop:
            # Only this invocation's caught error is evidence. Owner return values
            # and stored status do not establish runtime completion.
            return self.normalize_stop_report(session.id, {
                'session_id': session.id, 'action': 'pause',
                'status': 'failed' if stop_failed else 'unverified',
                'reason': 'stop_path_error' if stop_failed else 'stop_unverified',
                'runtime_state': 'unverified',
            })
        return 'Session stopped successfully.'

    @api.model
    def normalize_stop_report(self, session_id, result):
        """Allow-list the synchronous stop report; no owner proves stopped here."""
        if (isinstance(result, dict) and type(result.get('session_id')) is int
                and result['session_id'] == session_id and result.get('action') == 'pause'
                and result.get('runtime_state') == 'unverified'
                and ((result.get('status') == 'failed' and result.get('reason') == 'stop_path_error')
                     or (result.get('status') == 'unverified' and result.get('reason') == 'stop_unverified'))):
            return {key: result[key] for key in ('session_id', 'action', 'status', 'reason', 'runtime_state')}
        return {'session_id': session_id, 'action': 'pause', 'status': 'unverified',
                'reason': 'stop_unverified', 'runtime_state': 'unverified'}

    @api.model
    def restart_session(self, session):
        """Stop and restart the session."""
        self._emit_event(session, RuntimeEvents.RUNTIME_RESTARTED, 'Restarting Builder Session.')
        self.stop_session(session)
        self.env['nexora.runtime_service'].build_dependency_graph()
        return self.start_session(session)

    @api.model
    def recover_session(self, session):
        """Reattach active processes after Odoo restart or crash."""
        self._emit_event(session, RuntimeEvents.RUNTIME_RECOVERED, 'Initiating recovery.')
        runtime_service = self.env['nexora.runtime_service']
        order = runtime_service.build_dependency_graph()

        runtimes = self.env['nexora.runtime'].search([('builder_session_id', '=', session.id)])
        sorted_runtimes = sorted(
            runtimes,
            key=lambda r: order.index(r.runtime_type) if r.runtime_type in order else 999,
        )

        for runtime in sorted_runtimes:
            try:
                cap = self.env['nexora.runtime_capability'].search(
                    [('runtime_type', '=', runtime.runtime_type)], limit=1
                )
                service_name = cap.plugin_service if cap else False
                service = self.env.get(service_name) if service_name else None
                if service is not None and hasattr(service, 'recover_runtime_instance'):
                    service.recover_runtime_instance(runtime)
                else:
                    runtime_service._dispatch_runtime(runtime, 'refresh_runtime')
                if runtime.status == 'running':
                    runtime.health = 'healthy'
                    self._emit_event(session, RuntimeEvents.RUNTIME_RECOVERED, f'Runtime {runtime.runtime_type} recovered.', runtime=runtime)
            except Exception as e:
                import traceback
                _logger.error('Could not recover runtime %s: %s\n%s', runtime.runtime_type, e, traceback.format_exc())

        self._update_session_health_and_state(session)
        self._emit_event(session, RuntimeEvents.RUNTIME_RECOVERED, 'Recovery completed.')
        return 'Session recovered successfully.'

    @api.model
    def destroy_session(self, session, report_cleanup=False):
        """Stop runtimes, delete workspace, close session."""
        self.stop_session(session)

        cleanup = 'not_required'
        if session.workspace_id:
            workspace = session.workspace_id
            cleanup = 'failed'
            try:
                with self.env.cr.savepoint():
                    session.write({'workspace_id': False})
                    self.env['nexora.workspace_service'].delete_workspace(workspace)
                    workspace.unlink()
                cleanup = 'completed'
            except Exception as e:
                _logger.warning('Error during workspace cleanup: %s', e)

        session.status = 'cancelled'
        session.closed_at = fields.Datetime.now()
        messages = {
            'completed': 'Session cancelled; workspace cleanup completed. Runtime stop is not verified.',
            'not_required': 'Session cancelled; no associated workspace required cleanup. Runtime stop is not verified.',
            'failed': 'Session cancelled; workspace cleanup failed. Files may be partially or already removed. Runtime stop is not verified.',
        }
        self._emit_event(session, RuntimeEvents.SESSION_DESTROYED, messages[cleanup])
        result = {
            'session_id': session.id, 'cancelled': session.status == 'cancelled',
            'cleanup': cleanup,
            'reason': {'completed': 'cleanup_completed', 'not_required': 'no_workspace',
                       'failed': 'cleanup_failed'}[cleanup],
        }
        return result if report_cleanup else result['cancelled'] and cleanup in ('completed', 'not_required')

    @api.model
    def normalize_destroy_report(self, session_id, result):
        """Allow-list an identity-bound result without exposing arbitrary RPC data."""
        reasons = {'completed': 'cleanup_completed', 'not_required': 'no_workspace',
                   'failed': 'cleanup_failed'}
        if (isinstance(result, dict) and type(result.get('session_id')) is int
                and result['session_id'] == session_id
                and type(result.get('cancelled')) is bool
                and isinstance(result.get('cleanup'), str)
                and result['cleanup'] in reasons
                and result.get('reason') == reasons[result['cleanup']]):
            return {key: result[key] for key in ('session_id', 'cancelled', 'cleanup', 'reason')}
        return {'session_id': session_id, 'cancelled': None,
                'cleanup': 'unverified', 'reason': 'outcome_unverified'}

    # =================================================================
    # GIT MANAGEMENT
    # =================================================================

    @api.model
    def git_initialize(self, session):
        """Initialize a git repository in the workspace."""
        ws = self._require_workspace(session)
        git_service = self.env['nexora.git_service']
        runtime = self._get_git_runtime(session)
        git_service.git_init(runtime)
        self._emit_event(session, RuntimeEvents.GIT_INITIALIZED, 'Git repository initialized.')
        return True

    @api.model
    def git_stage_and_commit(self, session, message):
        """Stage all changes and commit."""
        runtime = self._get_git_runtime(session)
        git_service = self.env['nexora.git_service']
        git_service.git_commit(runtime, message)
        self._emit_event(session, RuntimeEvents.GIT_COMMITTED, f'Committed: {message}')
        return True

    @api.model
    def git_checkpoint(self, session, label=''):
        """Create a named checkpoint (tagged commit)."""
        runtime = self._get_git_runtime(session)
        git_service = self.env['nexora.git_service']
        checkpoint_msg = f'[Nexora Checkpoint] {label}' if label else '[Nexora Checkpoint]'
        git_service.git_commit(runtime, checkpoint_msg)

        # Tag the checkpoint
        ws_path = git_service._get_workspace_path(runtime)
        tag_name = f'checkpoint_{fields.Datetime.now().strftime("%Y%m%d_%H%M%S")}'
        git_service._run_git(ws_path, ['tag', tag_name])

        self._emit_event(session, RuntimeEvents.GIT_CHECKPOINT_CREATED, f'Checkpoint: {tag_name} - {label}')
        return tag_name

    @api.model
    def git_rollback(self, session, commit_hash):
        """Rollback to a specific commit."""
        runtime = self._get_git_runtime(session)
        git_service = self.env['nexora.git_service']
        ws_path = git_service._get_workspace_path(runtime)
        git_service._run_git(ws_path, ['revert', '--no-commit', f'{commit_hash}..HEAD'])
        git_service._run_git(ws_path, ['commit', '-m', f'[Nexora] Rollback to {commit_hash[:8]}'])
        git_service._sync_state_to_db(runtime)
        self._emit_event(session, RuntimeEvents.GIT_ROLLBACK, f'Rolled back to {commit_hash[:8]}')
        return True

    @api.model
    def git_restore_checkpoint(self, session, tag_name):
        """Restore workspace to a checkpoint tag."""
        runtime = self._get_git_runtime(session)
        git_service = self.env['nexora.git_service']
        ws_path = git_service._get_workspace_path(runtime)

        stdout, _, code = git_service._run_git(ws_path, ['rev-parse', tag_name], raise_on_error=False)
        if code != 0:
            raise ValidationError(_(f'Checkpoint tag not found: {tag_name}'))

        commit_hash = stdout.strip()
        return self.git_rollback(session, commit_hash)

    @api.model
    def git_diff_summary(self, session):
        """Return a summary of uncommitted changes."""
        runtime = self._get_git_runtime(session)
        git_service = self.env['nexora.git_service']
        ws_path = git_service._get_workspace_path(runtime)

        stat_out, _, _ = git_service._run_git(ws_path, ['diff', '--stat'], raise_on_error=False)
        short_out, _, _ = git_service._run_git(ws_path, ['diff', '--shortstat'], raise_on_error=False)

        return {
            'stat': stat_out,
            'shortstat': short_out,
        }

    # =================================================================
    # AI INTEGRATION
    # =================================================================

    @staticmethod
    def _format_planning_requirements(raw_requirements, fallback_name=""):
        """Convert structured planning requirements into the canonical labeled brief
        format parsed by RequirementAnalyzer, preserving all user-entered fields."""
        import json
        if isinstance(raw_requirements, dict) and raw_requirements:
            business = str(raw_requirements.get('business_name') or fallback_name or '').strip()
            industry = str(raw_requirements.get('industry') or raw_requirements.get('business_category') or '').strip()
            pages = raw_requirements.get('required_pages') or ''
            if isinstance(pages, (list, tuple)):
                pages = ', '.join(str(p).strip() for p in pages if str(p).strip())
            else:
                pages = str(pages).strip()
            services = raw_requirements.get('services') or pages
            if isinstance(services, (list, tuple)):
                services = ', '.join(str(s).strip() for s in services if str(s).strip())
            else:
                services = str(services).strip()
            features = raw_requirements.get('features') or ''
            if isinstance(features, (list, tuple)):
                features = ', '.join(str(f).strip() for f in features if str(f).strip())
            else:
                features = str(features).strip()

            lines = []
            if business and industry:
                lines.append(f"Business: {business} - {industry}")
            elif business:
                lines.append(f"Business: {business}")
            elif industry:
                lines.append(f"Business: {fallback_name or 'Client'} - {industry}")
            if pages:
                lines.append(f"Required Pages: {pages}")
            if services:
                lines.append(f"Services: {services}")
            if features:
                lines.append(f"Features: {features}")
            for k, v in raw_requirements.items():
                if k not in ('business_name', 'industry', 'business_category', 'required_pages', 'services', 'features') and v:
                    lines.append(f"{k}: {v}")
            if lines:
                return "\n".join(lines)
            return fallback_name or ""
        if isinstance(raw_requirements, str):
            return raw_requirements.strip() or (fallback_name or "")
        if raw_requirements is not None and raw_requirements != {}:
            return json.dumps(raw_requirements)
        return fallback_name or ""

    @api.model
    def _resolve_session_requirements(self, session, requirements=None):
        """Resolve generation requirements from explicit input, persisted session
        planning job metadata, or session project/name fallback."""
        fallback_name = getattr(session, 'project_name', '') or getattr(session, 'name', '') or ""
        raw_requirements = requirements
        if raw_requirements is None and getattr(session, 'id', None):
            try:
                planner_svc = self.env.get('nexora.project_planner_service') if hasattr(self.env, 'get') else self.env['nexora.project_planner_service']
                if planner_svc is not None and hasattr(planner_svc, 'get_session_requirements'):
                    planned_reqs = planner_svc.get_session_requirements(session.id)
                    if planned_reqs:
                        raw_requirements = planned_reqs
            except Exception as e:
                _logger.warning("Could not load planned requirements for session %s: %s", getattr(session, 'id', '?'), e)
        return BuilderSessionService._format_planning_requirements(raw_requirements, fallback_name=fallback_name)

    @api.model
    def run_generation(self, session, mode='FULL', targets=None, requirements=None):
        """
        Execute the generation pipeline through the GenerationCoordinator and WebsiteGenerationPipeline.
        """
        if mode != 'MUTATION':
            # Share runtime's metadata validation before creating a workspace
            # or spending inference; leave the configuration itself untouched.
            self.env['nexora.builder_configuration_service'].validate_configuration(
                session.builder_configuration_id.id)
        session = self._lock_generation_session(session)
        materialization_review_failed = False
        if mode == 'MUTATION':
            # Materialization cannot replace the durable generation verdict.
            # Read the same review history used by the session action/Console.
            import json
            review_event = self.env['nexora.runtime_event'].search([
                ('builder_session_id', '=', session.id),
                ('runtime_type', '=', 'generation_review')], order='id desc', limit=1)
            try:
                review = json.loads(review_event.message).get('review_result', {}) if review_event else {}
                materialization_review_failed = bool(review_event) and not (
                    review.get('decision') == 'accepted' and review.get('contract_valid') is True)
            except (ValueError, TypeError, AttributeError):
                materialization_review_failed = True
            materialization_review_failed |= session.status == 'failed'
        if session.status == 'draft':
            self.transition_state(session, 'preparing', 'Preparing the managed workspace.')

        try:
            self._ensure_generation_workspace(session)
            self.transition_state(session, 'generating', 'Generation pipeline started.')
            if mode != 'MUTATION':
                session.generation_attempts += 1
                session.last_generation_at = fields.Datetime.now()
            if mode != 'MUTATION':
                try:
                    plan_model = self.env.get('nexora.execution_plan') if hasattr(self.env, 'get') else self.env['nexora.execution_plan']
                    if plan_model is not None:
                        plan_tbl = plan_model.sudo() if hasattr(plan_model, 'sudo') else plan_model
                        plan = plan_tbl.search(
                            [('builder_session_id', '=', session.id)],
                            order='id desc',
                            limit=1,
                        )
                        if plan and getattr(plan, 'status', None) == 'validated':
                            plan.write({'status': 'executing'})
                except psycopg2.Error:
                    raise
                except Exception as plan_err:
                    _logger.warning("Could not mark execution plan as executing: %s", plan_err)
        except psycopg2.Error:
            raise
        except Exception as e:
            if session.status == 'preparing':
                self.transition_state(session, 'failed', f'Generation preparation failed: {e}')
            raise

        coordinator = None
        try:
            from odoo.addons.nexora_studio.services.generation.core.generation_coordinator import GenerationCoordinator
            
            # The orchestrator is standard env or whatever is needed by AI calls
            orchestrator = self.env['nexora.ai_provider_manager']
            coordinator = GenerationCoordinator(orchestrator)
            # Review/materialization precede canonical persistence. Do not
            # project terminal success until this service saves the artifact.
            coordinator.event_bus.defer_completion()
            
            # Resolve requirements from explicit input, planning job, or session project_name
            raw_requirements = self._resolve_session_requirements(session, requirements)
            context_id = str(session.session_uuid)
            
            from odoo.addons.nexora_studio.services.generation.core.generated_review_handoff import generation_review_capture, generated_build_pair
            # The marker is an Odoo-owned canary decision, not a request parameter.
            review_gate = getattr(session, '_frontend_canary_enabled', None)
            with generation_review_capture(session, bool(mode != 'MUTATION' and review_gate and review_gate())) as review_capture:
                result_context = coordinator.start_generation(raw_requirements, session, context_id, mode=mode)

            if result_context and result_context.state.name == "COMPLETED":
                if mode != 'MUTATION' and result_context.metadata.get('supervisor_accepted') is not True:
                    raise ValidationError(_('Generation materialized, but Supervisor acceptance is unverified.'))
                # Phase 50A: SAVE canonical composition back to a durable workspace version
                # But do NOT create a new version if we are just materializing a mutation (Phase 50C)
                if mode != 'MUTATION':
                    previous_id = session.active_version_id.id if session.active_version_id else False
                    try:
                        import json
                        comp_hier = result_context.artifact.architecture.component_hierarchy
                        editor_props = getattr(result_context.artifact.component_tree, 'editor_props', {})
                        
                        layout_dict_to_save = dict(comp_hier) if comp_hier else {}
                        last_pattern = result_context.metadata.get("architecture_last_pattern")
                        if last_pattern:
                            layout_dict_to_save["_meta_last_pattern"] = last_pattern
                        
                        theme = getattr(result_context.artifact, 'theme', None)
                        theme_dict = {}
                        if theme:
                            theme_dict = {
                                'colors': getattr(theme, 'colors', {}) or {},
                                'font_heading': getattr(theme, 'font_heading', 'Inter') or 'Inter',
                                'font_body': getattr(theme, 'font_body', 'Inter') or 'Inter',
                                'design_tokens': getattr(theme, 'design_tokens', {}) or {},
                                'typography_scale': getattr(theme, 'typography_scale', {}) or {},
                                'spacing_system': getattr(theme, 'spacing_system', {}) or {},
                                'radius': getattr(theme, 'radius', '') or '',
                                'shadows': getattr(theme, 'shadows', '') or '',
                                'motion': getattr(theme, 'motion', {}) or {},
                            }
                            vd = (getattr(result_context.artifact, 'generation_metadata', {}) or {}).get('visual_direction') or {}
                            if vd:
                                theme_dict['palette_family'] = vd.get('palette_family')
                                theme_dict['density'] = vd.get('density')
                                theme_dict['corner_style'] = vd.get('corner_style')
                                theme_dict['depth_level'] = vd.get('depth_level')

                        from dataclasses import asdict
                        review_kwargs = {}
                        if review_capture is not None:
                            from .generation.core.review_diagnostics import artifact_identity
                            artifact = result_context.artifact
                            browser = artifact.validation.browser_validation or {}
                            final = artifact.validation.final_acceptance or {}
                            review_kwargs['frontend_build'] = generated_build_pair(
                                review_capture, artifact_identity=artifact_identity(artifact),
                                rendered_files_identity=artifact.generation_metadata.get('rendered_files_identity'),
                                browser=browser, final=final)
                            review_kwargs['require_frontend_build'] = True
                        new_version = self._persist_canonical_version(session, {
                            'name': f"Generation {session.generation_attempts}",
                            'session_id': session.id,
                            'parent_version_id': session.active_version_id.id if session.active_version_id else False,
                            'layout_data': json.dumps(layout_dict_to_save) if layout_dict_to_save else '{}',
                            'component_tree_data': json.dumps({'editor_props': editor_props}) if editor_props else '{}',
                            'theme_data': json.dumps(theme_dict) if theme_dict else '{}',
                            'content_data': json.dumps(asdict(result_context.artifact.content)),
                            'assets_data': json.dumps(asdict(result_context.artifact.assets)),
                            'approval_status': 'pending' if review_kwargs else 'approved',
                            'change_summary': json.dumps({'review': {}} if review_kwargs else
                                                         {'review':result_context.metadata.get('supervisor_review',{})})
                        }, **review_kwargs)
                        _logger.info("Phase 50A: Saved canonical component identity to BuilderWorkspaceVersion %s", new_version.id)
                    except (psycopg2.Error, _CanonicalArtifactSaveError):
                        raise
                    except Exception:
                        raise _CanonicalArtifactSaveError(previous_id, 'serialization') from None

                    try:
                        plan_model = self.env.get('nexora.execution_plan') if hasattr(self.env, 'get') else self.env['nexora.execution_plan']
                        if plan_model is not None:
                            plan_tbl = plan_model.sudo() if hasattr(plan_model, 'sudo') else plan_model
                            plan = plan_tbl.search(
                                [('builder_session_id', '=', session.id)],
                                order='id desc',
                                limit=1,
                            )
                            if plan and getattr(plan, 'status', None) != 'completed':
                                plan.write({'status': 'completed'})
                    except psycopg2.Error:
                        raise
                    except Exception as plan_err:
                        _logger.warning("Could not update execution plan status on completion: %s", plan_err)

                # Generation never issues/rotates client credentials or guesses
                # an environment by name/latest-ready. The existing explicit
                # administrator provisioning flow owns client API credentials;
                # an unbound preview must retain its unavailable/error state.
                completion_reason = ('Workspace materialization completed; no inference or Supervisor review performed.'
                                     if mode == 'MUTATION' else
                                     'Generation successfully completed and verified by Supervisor.')
                if review_capture is not None:
                    completion_reason = 'Generation saved. Visual review is pending.'
                completion_state = 'failed' if materialization_review_failed else 'completed'
                if materialization_review_failed:
                    completion_reason += ' Existing failed Supervisor review retained.'
                self.transition_state(session, completion_state, completion_reason)
                if materialization_review_failed:
                    session.current_stage = 'Supervisor review failed'
                self._update_session_health_and_state(session)
                if materialization_review_failed or review_capture is not None:
                    coordinator.event_bus.discard_completion()
                else:
                    coordinator.event_bus.release_completion(
                        session.active_version_id.id if session.active_version_id else False)
                # Phase 47.29: surface the EXISTING composition manifest
                # (pattern, per-section modes, deterministic percentage,
                # fallback/asset evidence) to the operator through the
                # EXISTING runtime-event timeline — the session form's
                # event log. Measurement-only evidence, bounded text,
                # no new model or schema.
                try:
                    self._emit_event(
                        session, (RuntimeEvents.GENERATION_ARTIFACT_GENERATED if mode == 'MUTATION' or review_capture is not None
                                  else RuntimeEvents.GENERATION_COMPLETED),
                        _composition_summary(
                            getattr(result_context, 'metadata', None) or {}))
                except Exception as emit_error:
                    _logger.warning(
                        'Composition summary event failed for session %s: %s',
                        session.session_uuid, emit_error)
            else:
                # Preserve original pipeline error if available
                pipeline_error = result_context.metadata.get('pipeline_error') if result_context and hasattr(result_context, 'metadata') else None
                error_msg = f"Pipeline did not complete successfully. State: {result_context.state.name if result_context else 'None'}"
                if pipeline_error:
                    error_msg += f" | {pipeline_error}"
                raise Exception(error_msg)
            return True
        except psycopg2.Error:
            raise  # No ORM reads/writes in a potentially aborted transaction.
        except Exception as e:
            if isinstance(e, _CanonicalArtifactSaveError) and not e.can_report:
                raise  # Savepoint entry/cleanup did not establish a safe boundary.
            if isinstance(e, _CanonicalArtifactSaveError):
                _logger.error('Canonical artifact persistence failed (phase=%s)', e.phase)
            else:
                _logger.error('Generation failed for session %s: %s', session.session_uuid, e)
            if mode != 'MUTATION':
                try:
                    plan_model = self.env.get('nexora.execution_plan') if hasattr(self.env, 'get') else self.env['nexora.execution_plan']
                    if plan_model is not None:
                        plan_tbl = plan_model.sudo() if hasattr(plan_model, 'sudo') else plan_model
                        plan = plan_tbl.search(
                            [('builder_session_id', '=', session.id)],
                            order='id desc',
                            limit=1,
                        )
                        if plan and getattr(plan, 'status', None) in ('validated', 'executing'):
                            plan.write({'status': 'failed'})
                except psycopg2.Error:
                    raise
                except Exception:
                    pass
            if isinstance(e, _CanonicalArtifactSaveError):
                return self._report_canonical_save_failure(session, result_context, e, coordinator)
            review = getattr(locals().get('result_context'), 'metadata', {}).get('supervisor_review')
            if review:
                # Return a business failure, so the RPC can commit the retained
                # workspace, review history and failed status rather than
                # rolling everything back as a transport exception.
                from dataclasses import asdict
                import json
                artifact = result_context.artifact
                previous_id = session.active_version_id.id if session.active_version_id else False
                try:
                    if artifact.content.pages:
                        self._persist_canonical_version(session, {
                            'name':'Retained artifact — Supervisor review failed', 'session_id':session.id,
                            'parent_version_id':previous_id,
                            'approval_status':('rejected' if review.get('artifact_review_state','reviewed_rejected')=='reviewed_rejected' else 'pending'),
                            'change_summary':json.dumps({'review':review}),
                            'content_data':json.dumps(asdict(artifact.content)),
                            'assets_data':json.dumps(asdict(artifact.assets)),
                            'theme_data':json.dumps(asdict(artifact.theme)),
                            'layout_data':json.dumps(artifact.architecture.component_hierarchy),
                            'component_tree_data':json.dumps({'editor_props':artifact.component_tree.editor_props}),
                        })
                except psycopg2.Error:
                    raise
                except _CanonicalArtifactSaveError as save_failure:
                    if not save_failure.can_report:
                        raise
                    return self._report_canonical_save_failure(session, result_context, save_failure, coordinator)
                except Exception:
                    return self._report_canonical_save_failure(session, result_context,
                        _CanonicalArtifactSaveError(previous_id, 'serialization'), coordinator)
                self._emit_event(session, RuntimeEvents.SESSION_ERROR, 'Supervisor review failed; artifact retained.')
                self.transition_state(session, 'failed', 'Supervisor review failed; artifact retained.')
                session.current_stage = 'Supervisor review failed'
                return {'status':'error','error':'Supervisor review failed; artifact retained.', 'review':review}
            self._emit_event(session, RuntimeEvents.SESSION_ERROR, 'Generation failed; see bounded diagnostic history.')
            self.transition_state(session, 'failed', 'Generation failed; see bounded diagnostic history.')
            raise
        finally:
            if coordinator is not None:
                coordinator.event_bus.discard_completion()

    @api.model
    def _persist_canonical_version(self, session, values):
        """Atomic version/pointer save, not an enclosing-transaction commit."""
        previous_id = session.active_version_id.id if session.active_version_id else False
        boundary = None
        phase = 'savepoint_open'
        try:
            with self.env.cr.savepoint() as boundary:
                phase = 'version_create'
                version = self.env['nexora.builder.workspace.version'].create(values)
                phase = 'active_version_update'
                session.write({'active_version_id': version.id})
                phase = 'savepoint_flush'
            return version
        except psycopg2.Error:
            raise  # No ORM reporting, local transaction retry or commit.
        except Exception:
            raise _CanonicalArtifactSaveError(
                previous_id, phase, can_report=bool(boundary and boundary.closed),
            ) from None

    @api.model
    def _report_canonical_save_failure(self, session, context, failure, coordinator):
        """Bounded business failure; leave the previous canonical artifact intact."""
        import json
        from .generation.core.review_diagnostics import artifact_identity
        from .generation.events.events import GenerationFailed
        identity = None
        try:
            identity = artifact_identity(context.artifact)
        except (TypeError, ValueError, AttributeError):
            pass
        persistence = {
            'status': 'failed', 'phase': failure.phase,
            'previous_version_id': failure.previous_id,
            'artifact_identity': identity, 'business_commit_confirmed': False,
        }
        message = 'Canonical artifact persistence failed; generation did not complete.'
        coordinator.event_bus.discard_completion()
        coordinator.event_bus.publish(GenerationFailed(
            session_id=str(session.id), generation_id=context.context_id,
            correlation_id=context.context_id, current_state='FAILED', error=message,
            metadata={'error_code': 'canonical_persistence_failed', 'persistence': persistence},
        ))
        self._emit_event(session, RuntimeEvents.SESSION_ERROR,
                         json.dumps({'message': message, 'persistence': persistence}))
        self.transition_state(session, 'failed', message)
        session.current_stage = 'Canonical persistence failed'
        return {'status': 'error', 'error': message, 'error_code': 'canonical_persistence_failed',
                'persistence': persistence, 'review': context.metadata.get('supervisor_review') or {}}

    @api.model
    def cancel_generation(self, session):
        """Request graceful cancellation of an active generation pipeline."""
        self.transition_state(session, 'cancelled', 'User requested graceful cancellation.')
        self._emit_event(session, RuntimeEvents.SESSION_STATE_CHANGED, 'Graceful cancellation requested.')
        # Assuming GenerationStateManager reads session status or another mechanism interrupts it
        return True

    @api.model
    def apply_property_mutation(self, session, instance_id, property_name, property_value):
        """Phase 50C & Phase 53: Apply a bounded property or theme mutation."""
        if instance_id == 'theme':
            return self.apply_theme_mutation(session, property_name, property_value)

        from odoo.addons.nexora_studio.services.generation.core.editor_schema import validate_editor_props, _CATEGORY_SCHEMA
        
        # 1. Validate property support dynamically against schema
        target_category = None
        valid_values = None
        for cat, props in _CATEGORY_SCHEMA.items():
            if property_name in props:
                target_category = cat
                valid_values = props[property_name]
                break
                
        if not target_category:
            raise ValueError(f"Property '{property_name}' is not supported by the canonical schema.")
            
        if valid_values is not None and property_value not in valid_values:
            raise ValueError(f"Invalid value '{property_value}' for property '{property_name}'.")
            
        # 2. Get current active version
        version = session.active_version_id
        if not version:
            raise ValueError("No active workspace version exists to mutate.")
            
        # 3. Parse layout and verify instance existence
        import json
        layout_data = json.loads(version.layout_data or '{}')
        instance_exists = False
        for page_data in layout_data.values():
            if isinstance(page_data, dict) and page_data.get('type') == 'page':
                if instance_id in page_data.get('section_instances', []):
                    instance_exists = True
                    break
        if not instance_exists:
            raise ValueError(f"Instance '{instance_id}' not found in canonical component tree.")
            
        # 4. Extract existing editor_props and apply mutation
        component_tree_data = json.loads(version.component_tree_data or '{}')
        editor_props = component_tree_data.get('editor_props', {})
        
        if instance_id not in editor_props:
            editor_props[instance_id] = {}
        if target_category not in editor_props[instance_id]:
            editor_props[instance_id][target_category] = {}
            
        editor_props[instance_id][target_category][property_name] = property_value
        
        # Validate the constructed dict using canonical schema
        clean_node_props = validate_editor_props(editor_props[instance_id])
        editor_props[instance_id] = clean_node_props
        
        component_tree_data['editor_props'] = editor_props
        
        # 5. Create new version preserving theme_data
        new_version = self.env['nexora.builder.workspace.version'].create({
            'name': f"Mutation ({property_name})",
            'session_id': session.id,
            'parent_version_id': version.id,
            'layout_data': json.dumps(layout_data),
            'component_tree_data': json.dumps(component_tree_data),
            'theme_data': version.theme_data or '{}',
            'content_data': version.content_data or '{}',
            'assets_data': version.assets_data or '{}',
            'approval_status': version.approval_status if version.approval_status in ('rejected','pending') else 'auto_committed',
            'version_number': version.version_number + 1
        })
        session.write({'active_version_id': new_version.id})
        self._emit_event(session, 'PropertyMutated', f"Property {property_name} mutated on {instance_id}")
        
        # 6. Re-run generation pipeline to materialize
        self.run_generation(session, mode='MUTATION')
        return True

    @api.model
    def apply_theme_mutation(self, session, property_name, property_value):
        """Phase 53: Apply a canonical theme / design token mutation."""
        from odoo.addons.nexora_studio.services.generation.engines.theme_engine import (
            _PALETTE_FAMILIES, _WEBFONT_FAMILIES, _FONT_PAIRS,
            _DENSITY_SCALES, _CORNER_SCALES, _DEPTH_SCALES, _derive_palette
        )
        import json
        import re

        version = session.active_version_id
        if not version:
            raise ValueError("No active workspace version exists to mutate.")

        # Load existing theme_data or canonical defaults
        theme_data = json.loads(version.theme_data or '{}') if version.theme_data else {}
        palette_family = theme_data.get('palette_family') or 'slate'
        if palette_family not in _PALETTE_FAMILIES:
            palette_family = 'slate'
        theme_data['palette_family'] = palette_family

        default_palette = _derive_palette(palette_family)
        colors = dict(default_palette)
        if isinstance(theme_data.get('colors'), dict):
            colors.update({k: v for k, v in theme_data['colors'].items() if v})
        theme_data['colors'] = colors

        theme_data.setdefault('font_heading', default_palette.get('font_heading', 'Inter'))
        theme_data.setdefault('font_body', default_palette.get('font_body', 'Inter'))
        theme_data.setdefault('font_pair', 'grotesk_tech')
        theme_data.setdefault('density', 'standard')
        theme_data.setdefault('corner_style', 'soft')
        theme_data.setdefault('depth_level', 'subtle')

        # Validate and apply mutation
        if property_name == 'palette_family':
            if property_value not in _PALETTE_FAMILIES:
                valid_families = ", ".join(sorted(_PALETTE_FAMILIES.keys()))
                raise ValueError(f"Invalid palette family '{property_value}'. Supported: {valid_families}")
            theme_data['palette_family'] = property_value
            theme_data['colors'] = _derive_palette(property_value)
            family_defaults = _PALETTE_FAMILIES[property_value]
            theme_data['font_heading'] = family_defaults.get('font_heading', theme_data['font_heading'])
            theme_data['font_body'] = family_defaults.get('font_body', theme_data['font_body'])

        elif property_name in (
            'primary', 'secondary', 'accent', 'background', 'surface',
            'foreground', 'text', 'muted', 'border', 'card', 'primary_foreground'
        ):
            if not isinstance(property_value, str) or not re.match(r'^#(?:[0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$', property_value.strip()):
                raise ValueError(f"Invalid hex color '{property_value}' for '{property_name}'.")
            norm_key = 'foreground' if property_name == 'text' else property_name
            theme_data['colors'][norm_key] = property_value.strip()

        elif property_name == 'font_pair':
            if property_value not in _FONT_PAIRS:
                valid_pairs = ", ".join(sorted(_FONT_PAIRS.keys()))
                raise ValueError(f"Invalid font pair '{property_value}'. Supported: {valid_pairs}")
            heading, body = _FONT_PAIRS[property_value]
            theme_data['font_pair'] = property_value
            theme_data['font_heading'] = heading
            theme_data['font_body'] = body

        elif property_name == 'font_heading':
            if property_value not in _WEBFONT_FAMILIES:
                valid_fonts = ", ".join(sorted(_WEBFONT_FAMILIES))
                raise ValueError(f"Invalid heading font '{property_value}'. Supported: {valid_fonts}")
            theme_data['font_heading'] = property_value

        elif property_name == 'font_body':
            if property_value not in _WEBFONT_FAMILIES:
                valid_fonts = ", ".join(sorted(_WEBFONT_FAMILIES))
                raise ValueError(f"Invalid body font '{property_value}'. Supported: {valid_fonts}")
            theme_data['font_body'] = property_value

        elif property_name == 'density':
            if property_value not in _DENSITY_SCALES:
                valid_scales = ", ".join(sorted(_DENSITY_SCALES.keys()))
                raise ValueError(f"Invalid density '{property_value}'. Supported: {valid_scales}")
            theme_data['density'] = property_value

        elif property_name == 'corner_style':
            if property_value not in _CORNER_SCALES:
                valid_scales = ", ".join(sorted(_CORNER_SCALES.keys()))
                raise ValueError(f"Invalid corner style '{property_value}'. Supported: {valid_scales}")
            theme_data['corner_style'] = property_value

        elif property_name == 'depth_level':
            if property_value not in _DEPTH_SCALES:
                valid_scales = ", ".join(sorted(_DEPTH_SCALES.keys()))
                raise ValueError(f"Invalid depth level '{property_value}'. Supported: {valid_scales}")
            theme_data['depth_level'] = property_value

        else:
            raise ValueError(f"Property '{property_name}' is not supported by the canonical theme schema.")

        # Create new version preserving layout_data and component_tree_data
        new_version = self.env['nexora.builder.workspace.version'].create({
            'name': f"Theme Mutation ({property_name})",
            'session_id': session.id,
            'parent_version_id': version.id,
            'layout_data': version.layout_data or '{}',
            'component_tree_data': version.component_tree_data or '{}',
            'theme_data': json.dumps(theme_data),
            'content_data': version.content_data or '{}',
            'assets_data': version.assets_data or '{}',
            'approval_status': version.approval_status if version.approval_status in ('rejected','pending') else 'auto_committed',
            'version_number': version.version_number + 1
        })
        session.write({'active_version_id': new_version.id})
        self._emit_event(session, 'version.committed', f"Theme property {property_name} updated to {property_value}")

        # Materialize tokens to workspace stylesheet
        self._materialize_theme_tokens(session, theme_data)

        # Re-run generation pipeline in MUTATION mode to keep artifacts in sync
        try:
            self.run_generation(session, mode='MUTATION')
        except psycopg2.Error:
            raise  # Database recovery belongs to the enclosing transaction.
        except Exception as e:
            _logger.warning("Pipeline mutation refresh failed (theme materialized): %s", e)

        return True

    @api.model
    def _materialize_theme_tokens(self, session, theme_dict):
        """Materialize canonical theme tokens into the workspace src/styles/tokens.css."""
        if not session.workspace_id or not session.workspace_id.workspace_path:
            return False
        ws_path = session.workspace_id.workspace_path
        tokens_dir = os.path.join(ws_path, 'src', 'styles')
        tokens_file = os.path.join(tokens_dir, 'tokens.css')
        try:
            import json
            import re
            from odoo.addons.nexora_studio.services.design.render_domain import RenderToken
            from odoo.addons.nexora_studio.services.design.providers.react_provider import ReactRenderingProvider
            from odoo.addons.nexora_studio.services.generation.engines.theme_engine import (
                _DENSITY_SCALES, _CORNER_SCALES, _DEPTH_SCALES
            )

            tokens = []
            colors = theme_dict.get('colors') or {}
            for key in ('primary', 'primary_foreground', 'secondary', 'accent', 'background', 'surface', 'foreground', 'border', 'muted', 'card'):
                val = colors.get(key)
                if val:
                    tokens.append(RenderToken(name=key, token_type='color', value=str(val), category='brand'))
                    if key == 'foreground':
                        tokens.append(RenderToken(name='text', token_type='color', value=str(val), category='brand'))
            
            font_heading = theme_dict.get('font_heading') or 'Inter'
            font_body = theme_dict.get('font_body') or 'Inter'
            serif_hint = 'Georgia, serif' if any(kw in font_heading.lower() for kw in ('playfair', 'lora', 'cormorant')) else 'system-ui, sans-serif'
            tokens.append(RenderToken(name='heading', token_type='font', value=f"'{font_heading}', {serif_hint}", category='typography'))
            tokens.append(RenderToken(name='body', token_type='font', value=f"'{font_body}', system-ui, sans-serif", category='typography'))

            density = theme_dict.get('density') or 'standard'
            density_scale = _DENSITY_SCALES.get(density, _DENSITY_SCALES['standard'])
            for k, v in density_scale.items():
                tokens.append(RenderToken(name=k, token_type='spacing', value=str(v), category='layout'))

            corner_style = theme_dict.get('corner_style') or 'soft'
            corner_scale = _CORNER_SCALES.get(corner_style, _CORNER_SCALES['soft'])
            for k, v in corner_scale.items():
                tokens.append(RenderToken(name=k, token_type='radius', value=str(v), category='layout'))

            depth_level = theme_dict.get('depth_level') or 'subtle'
            depth_scale = _DEPTH_SCALES.get(depth_level, _DEPTH_SCALES['subtle'])
            for k, v in depth_scale.items():
                tokens.append(RenderToken(name=k, token_type='shadow', value=str(v), category='layout'))

            provider = ReactRenderingProvider()
            css = provider._generate_tokens_css(tokens)

            # Check if tailwind is used in workspace
            pkg_path = os.path.join(ws_path, 'package.json')
            if os.path.exists(pkg_path):
                try:
                    with open(pkg_path, 'r', encoding='utf-8') as pf:
                        pkg_data = json.load(pf)
                        if 'tailwindcss' in (pkg_data.get('dependencies') or {}) or 'tailwindcss' in (pkg_data.get('devDependencies') or {}):
                            css = provider._apply_tailwind_theme(css)
                except Exception:
                    pass

            os.makedirs(tokens_dir, exist_ok=True)
            with open(tokens_file, 'w', encoding='utf-8') as f:
                f.write(css)

            # Update Google Fonts link in index.html if present
            index_path = os.path.join(ws_path, 'index.html')
            if os.path.exists(index_path):
                try:
                    with open(index_path, 'r', encoding='utf-8') as inf:
                        html_content = inf.read()
                    fonts_url = provider._google_fonts_css_url([font_heading, font_body])
                    new_html = re.sub(
                        r'https://fonts\.googleapis\.com/css2\?[^"\']+',
                        fonts_url,
                        html_content
                    )
                    if new_html != html_content:
                        with open(index_path, 'w', encoding='utf-8') as inf:
                            inf.write(new_html)
                except Exception as e:
                    _logger.warning("Could not patch Google Fonts URL in index.html: %s", e)

            return True
        except Exception as e:
            _logger.error("Failed to materialize theme tokens: %s", e)
            return False

    @api.model
    def undo_mutation(self, session):
        """Phase 50I & Phase 53: Canonical Undo."""
        current_version = session.active_version_id
        if not current_version or not current_version.parent_version_id:
            return False
            
        session.write({'active_version_id': current_version.parent_version_id.id})
        self._emit_event(session, 'version.restored', f"Undo: reverted to version {session.active_version_id.version_uuid}")
        
        # Phase 53: Re-materialize theme tokens if present on reverted version
        reverted_version = session.active_version_id
        if reverted_version and reverted_version.theme_data:
            try:
                import json
                self._materialize_theme_tokens(session, json.loads(reverted_version.theme_data))
            except Exception as e:
                _logger.warning("Failed to materialize undone theme tokens: %s", e)

        self.run_generation(session, mode='MUTATION')
        return True
        
    @api.model
    def redo_mutation(self, session):
        """Phase 50I & Phase 53: Canonical Redo. Automatically selects the most recently created child version for branch linear semantics."""
        current_version = session.active_version_id
        if not current_version:
            return False
            
        # Due to model _order = 'create_date desc, version_number desc', this inherently picks the latest mutation branch.
        child_version = self.env['nexora.builder.workspace.version'].search(
            [('parent_version_id', '=', current_version.id), ('session_id', '=', session.id)],
            limit=1
        )
        
        if not child_version:
            return False
            
        session.write({'active_version_id': child_version.id})
        self._emit_event(session, 'version.restored', f"Redo: forwarded to version {child_version.version_uuid}")
        
        # Phase 53: Re-materialize theme tokens if present on redone version
        if child_version.theme_data:
            try:
                import json
                self._materialize_theme_tokens(session, json.loads(child_version.theme_data))
            except Exception as e:
                _logger.warning("Failed to materialize redone theme tokens: %s", e)

        self.run_generation(session, mode='MUTATION')
        return True

    @api.model
    def apply_ai_patch(self, session, prompt):
        """Request an AI patch on the current workspace."""
        ws = self._require_workspace(session)
        ws_path = ws.workspace_path

        provider_manager = self.env['nexora.ai_provider_manager']
        context_builder = self.env['nexora.context_builder']
        patch_engine = self.env['nexora.patch_engine']

        # Build context
        ai_ctx = context_builder.build(session)
        context_text = context_builder.to_prompt_text(ai_ctx)

        full_prompt = f'{context_text}\n\n## Developer Request\n{prompt}'

        # Route through AI
        response = provider_manager.route_request(
            'code_generation', full_prompt,
            parameters={'temperature': 0.3, 'max_tokens': 8192}
        )

        if response.get('error'):
            raise UserError(response['error'])

        # Apply via Patch Engine
        patch_result = patch_engine.apply(
            ws_path, response['response'],
            session_id=session.id, stage_name='Developer AI Patch',
        )

        # Audit
        provider_manager.log_audit(
            session_id=session.id, stage='Developer AI Patch',
            provider=response['provider'], model=response['model'],
            prompt=full_prompt, response=response['response'],
            parameters={'temperature': 0.3},
            diff=response.get('patch_diff', ''),
            files=', '.join(patch_result.get('applied_files', [])),
            execution_time=response.get('execution_time', 0),
            token_usage=response.get('token_usage', 0),
            error='; '.join(patch_result.get('errors', [])) or None,
        )

        self._emit_event(
            session, RuntimeEvents.AI_PATCH_APPLIED,
            f'{len(patch_result.get("applied_files", []))} files patched.'
        )
        return patch_result

    # =================================================================
    # SESSION STATUS & HEALTH
    # =================================================================

    @api.model
    def get_session_health(self, session):
        """Aggregate session health from all runtime records."""
        runtimes = self.env['nexora.runtime'].search([('builder_session_id', '=', session.id)])

        root_failed = False
        any_failed = False
        any_degraded = False
        all_healthy = True

        for r in runtimes:
            if r.status in ['error', 'failed'] or r.health in ['critical', 'failed']:
                any_failed = True
                all_healthy = False
                cap = self.env['nexora.runtime_capability'].search(
                    [('runtime_type', '=', r.runtime_type)], limit=1
                )
                if cap and cap.startup_priority <= 150:
                    root_failed = True
            elif r.health in ['warning', 'degraded']:
                any_degraded = True
                all_healthy = False
            elif r.status != 'running':
                all_healthy = False

        if root_failed or (any_failed and not runtimes):
            overall = 'failed'
        elif any_failed or any_degraded:
            overall = 'degraded'
        elif all_healthy and len(runtimes) > 0:
            overall = 'healthy'
        else:
            overall = 'unknown'

        session.runtime_health = overall
        return {
            'health': overall,
            'runtimes': {
                r.runtime_type: {'status': r.status, 'health': r.health}
                for r in runtimes
            },
        }

    @api.model
    def _update_session_health_and_state(self, session):
        """Reconcile session health and runtime_state."""
        health_info = self.get_session_health(session)
        overall = health_info['health']

        if overall == 'failed':
            session.runtime_state = 'error'
        elif overall in ('degraded', 'healthy'):
            session.runtime_state = 'running'
            if overall == 'healthy':
                session.runtime_errors = False
        else:
            if session.runtime_state not in ['starting', 'stopping', 'stopped']:
                session.runtime_state = 'stopped'
        session.runtime_last_activity = fields.Datetime.now()
        return overall

    @api.model
    def get_session_status(self, session):
        """Structured status dictionary."""
        if session.workspace_id:
            self.env['nexora.runtime_service'].refresh_runtime(session)
        self._update_session_health_and_state(session)
        return {
            'status': session.status,
            'runtime_state': session.runtime_state,
            'runtime_health': session.runtime_health,
            'progress': session.progress_percent,
            'current_stage': session.current_stage,
            'generation_attempts': session.generation_attempts,
        }

    @api.model
    def get_execution_plan(self, session):
        """Return topological startup/shutdown plan."""
        runtime_service = self.env['nexora.runtime_service']
        order = runtime_service.build_dependency_graph()
        return {'startup': list(order), 'shutdown': list(reversed(order))}

    @api.model
    def get_runtime_graph(self, session):
        """Return the runtime dependency graph."""
        runtime_service = self.env['nexora.runtime_service']
        runtime_service.synchronize_runtime_capabilities()
        capabilities = self.env['nexora.runtime_capability'].search([('enabled', '=', True)])
        nodes = [cap.runtime_type for cap in capabilities]
        edges = []
        for cap in capabilities:
            for dep in cap.dependency_ids:
                edges.append({'from': dep.runtime_type, 'to': cap.runtime_type})
        return {'nodes': nodes, 'edges': edges}

    # =================================================================
    # PROGRESS TRACKING
    # =================================================================

    @api.model
    def update_progress(self, session, stage_name, completed, total):
        """Update session progress tracking fields."""
        session.current_stage = stage_name
        session.completed_stages = completed
        session.total_stages = total
        session.progress_percent = (completed / total * 100) if total > 0 else 0
        session.last_activity = fields.Datetime.now()

    # =================================================================
    # VALIDATION
    # =================================================================

    @api.model
    def validate_session(self, session):
        """Comprehensive session validation."""
        errors = []

        # Workspace
        if not session.workspace_id:
            errors.append('No workspace linked.')
        elif not session.workspace_id.workspace_path:
            errors.append('Workspace path not set.')
        elif not os.path.isdir(session.workspace_id.workspace_path):
            errors.append('Workspace directory does not exist on disk.')

        # Configuration
        if not session.builder_configuration_id:
            errors.append('No builder configuration linked.')
        elif session.builder_configuration_id.status == 'draft':
            errors.append('Builder configuration is still in draft.')

        # AI Provider
        try:
            pm = self.env['nexora.ai_provider_manager']
            providers = pm.get_available_providers()
            available = [p for p in providers if p.get('available')]
            if not available:
                errors.append('No AI provider is available.')
        except Exception:
            errors.append('AI Provider Manager check failed.')

        # Git
        if session.workspace_id and session.workspace_id.workspace_path:
            git_dir = os.path.join(session.workspace_id.workspace_path, '.git')
            if not os.path.isdir(git_dir):
                errors.append('Git repository not initialized.')

        return {'valid': len(errors) == 0, 'errors': errors}

    # =================================================================
    # RUNTIME EVENTS
    # =================================================================

    @api.model
    def _emit_event(self, session, event_type, message, runtime=None, runtime_type='session'):
        """Emit a lifecycle event."""
        if self.env.context.get('nexora_review_simulated') is True:
            message = 'SIMULATED — ' + str(message)
        try:
            with self.env.cr.savepoint():
                r_type = runtime_type
                if runtime and hasattr(runtime, 'runtime_type') and runtime.runtime_type:
                    r_type = runtime.runtime_type
                self.env['nexora.runtime_event'].create({
                    'builder_session_id': session.id,
                    'runtime_id': runtime.id if runtime and hasattr(runtime, 'id') else False,
                    'runtime_type': r_type,
                    'event_type': event_type,
                    'timestamp': fields.Datetime.now(),
                    'message': message,
                })
        except Exception as e:
            _logger.warning('Could not emit event %s for session %s: %s', event_type, session.id, e)

    @api.model
    def get_runtime_events(self, session, limit=50):
        """Return chronological event list."""
        events = self.env['nexora.runtime_event'].search(
            [('builder_session_id', '=', session.id)], limit=limit
        )
        return [{
            'id': ev.id,
            'runtime_type': ev.runtime_type,
            'event_type': ev.event_type,
            'timestamp': str(ev.timestamp),
            'message': ev.message,
        } for ev in events]

    # =================================================================
    # HELPERS
    # =================================================================

    def _require_workspace(self, session):
        """Get workspace or raise."""
        ws = session.workspace_id
        if not ws:
            raise ValidationError(_('Session has no workspace.'))
        return ws

    def _get_git_runtime(self, session):
        """Get the git runtime for a session."""
        runtime = self.env['nexora.runtime'].search([
            ('builder_session_id', '=', session.id),
            ('runtime_type', '=', 'git'),
        ], limit=1)
        if not runtime:
            raise ValidationError(_('No Git runtime found for this session.'))
        return runtime

    # =================================================================
    # BACKWARD COMPATIBILITY ALIASES (Phase 6A-6E)
    # =================================================================

    @api.model
    def start_runtime(self, session):
        return self.start_session(session)

    @api.model
    def stop_runtime(self, session):
        return self.stop_session(session)

    @api.model
    def restart_runtime(self, session):
        return self.restart_session(session)

    @api.model
    def get_runtime_status(self, session):
        status_dict = self.get_session_status(session)
        return status_dict['runtime_state']
