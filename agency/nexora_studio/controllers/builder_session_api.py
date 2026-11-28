# -*- coding: utf-8 -*-
import json
from odoo import http
from odoo.http import request

class BuilderSessionAPI(http.Controller):

    def _check_auth(self):
        # We assume standard Odoo session auth is used by the frontend for now
        if not request.env.user or request.env.user._is_public():
            return False
        if not (request.env.user.has_group('nexora_studio.group_nexora_admin') or
                request.env.user.has_group('nexora_studio.group_nexora_super_admin')):
            return False
        return True

    def _error_response(self, status, message):
        return request.make_response(
            json.dumps({'error': message}),
            headers=[('Content-Type', 'application/json')],
            status=status
        )

    def _success_response(self, data, status=200):
        return request.make_response(
            json.dumps({'data': data}),
            headers=[('Content-Type', 'application/json')],
            status=status
        )

    @http.route('/api/v1/sessions', type='http', auth='user', methods=['GET'], csrf=False)
    def list_sessions(self, **kwargs):
        if not self._check_auth():
            return self._error_response(403, "Forbidden")
        
        sessions = request.env['nexora.builder_session'].search([])
        data = [{
            'id': s.id,
            'uuid': s.session_uuid,
            'name': s.name,
            'status': s.status,
            'runtime_state': s.runtime_state,
            'workspace_path': s.target_workspace_path,
        } for s in sessions]
        return self._success_response(data)

    @http.route('/api/v1/sessions', type='http', auth='user', methods=['POST'], csrf=False)
    def create_session(self, **kwargs):
        if not self._check_auth():
            return self._error_response(403, "Forbidden")
        try:
            payload = json.loads(request.httprequest.data)
            config_id = payload.get('builder_configuration_id')
            name = payload.get('name')
            if not config_id or not name:
                return self._error_response(400, "Missing builder_configuration_id or name")
                
            config = request.env['nexora.builder_configuration'].browse(int(config_id))
            if not config.exists():
                return self._error_response(400, "Invalid builder_configuration_id")
            
            session = request.env['nexora.builder_session_service'].create_session({
                'name': name,
                'builder_configuration_id': int(config_id),
            })
            return self._success_response({'uuid': session.session_uuid, 'id': session.id}, status=201)
        except Exception as e:
            return self._error_response(500, str(e))

    @http.route('/api/v1/sessions/<string:uuid>/start', type='http', auth='user', methods=['POST'], csrf=False)
    def start_session(self, uuid, **kwargs):
        if not self._check_auth():
            return self._error_response(403, "Forbidden")
        
        session = request.env['nexora.builder_session'].search([('session_uuid', '=', uuid)], limit=1)
        if not session:
            return self._error_response(404, "Session not found")
        
        try:
            request.env['nexora.builder_session_service'].start_session(session)
            return self._success_response({'message': 'Session started'})
        except Exception as e:
            return self._error_response(500, str(e))

    @http.route('/api/v1/sessions/<string:uuid>/stop', type='http', auth='user', methods=['POST'], csrf=False)
    def stop_session(self, uuid, **kwargs):
        if not self._check_auth():
            return self._error_response(403, "Forbidden")
            
        session = request.env['nexora.builder_session'].search([('session_uuid', '=', uuid)], limit=1)
        if not session:
            return self._error_response(404, "Session not found")
            
        try:
            service = request.env['nexora.builder_session_service']
            result = service.normalize_stop_report(
                session.id, service.stop_session(session, report_stop=True))
            message = ('Stop request encountered an error. Runtime state is unverified.'
                       if result['status'] == 'failed' else 'Stop outcome is unverified. Runtime state is unverified.')
            return self._success_response({'message': message, **result})
        except Exception as e:
            return self._error_response(500, str(e))

    @http.route('/api/v1/sessions/<string:uuid>/restart', type='http', auth='user', methods=['POST'], csrf=False)
    def restart_session(self, uuid, **kwargs):
        if not self._check_auth():
            return self._error_response(403, "Forbidden")
            
        session = request.env['nexora.builder_session'].search([('session_uuid', '=', uuid)], limit=1)
        if not session:
            return self._error_response(404, "Session not found")
            
        try:
            request.env['nexora.builder_session_service'].restart_session(session)
            return self._success_response({'message': 'Session restarted'})
        except Exception as e:
            return self._error_response(500, str(e))

    @http.route('/api/v1/sessions/<string:uuid>/recover', type='http', auth='user', methods=['POST'], csrf=False)
    def recover_session(self, uuid, **kwargs):
        if not self._check_auth():
            return self._error_response(403, "Forbidden")
            
        session = request.env['nexora.builder_session'].search([('session_uuid', '=', uuid)], limit=1)
        if not session:
            return self._error_response(404, "Session not found")
            
        try:
            request.env['nexora.builder_session_service'].recover_session(session)
            return self._success_response({'message': 'Session recovery initiated'})
        except Exception as e:
            return self._error_response(500, str(e))

    @http.route('/api/v1/sessions/<string:uuid>', type='http', auth='user', methods=['DELETE'], csrf=False)
    def destroy_session(self, uuid, **kwargs):
        if not self._check_auth():
            return self._error_response(403, "Forbidden")
            
        session = request.env['nexora.builder_session'].search([('session_uuid', '=', uuid)], limit=1)
        if not session:
            return self._error_response(404, "Session not found")
            
        try:
            service = request.env['nexora.builder_session_service']
            result = service.normalize_destroy_report(
                session.id, service.destroy_session(session, report_cleanup=True))
            status = ('success' if result['cancelled'] is True and result['cleanup'] in ('completed', 'not_required')
                      else 'partial' if result['cancelled'] is True and result['cleanup'] == 'failed'
                      else 'unverified')
            return self._success_response({'status': status, 'action': 'terminate', **result})
        except Exception as e:
            return self._error_response(500, str(e))

    @http.route('/api/v1/sessions/<string:uuid>/status', type='http', auth='user', methods=['GET'], csrf=False)
    def get_status(self, uuid, **kwargs):
        if not self._check_auth():
            return self._error_response(403, "Forbidden")
            
        session = request.env['nexora.builder_session'].search([('session_uuid', '=', uuid)], limit=1)
        if not session:
            return self._error_response(404, "Session not found")
            
        try:
            request.env['nexora.builder_session_service'].get_session_status(session)
            return self._success_response({
                'uuid': session.session_uuid,
                'runtime_state': session.runtime_state,
                'status': session.status,
                'progress_percent': session.progress_percent,
                'current_stage': session.current_stage
            })
        except Exception as e:
            return self._error_response(500, str(e))

    @http.route('/api/v1/sessions/<string:uuid>/composition', type='http', auth='user', methods=['GET'], csrf=False)
    def get_composition(self, uuid, **kwargs):
        if not self._check_auth():
            return self._error_response(403, "Forbidden")
            
        session = request.env['nexora.builder_session'].search([('session_uuid', '=', uuid)], limit=1)
        if not session:
            return self._error_response(404, "Session not found")
            
        try:
            version = session.sudo().active_version_id
            if not version:
                version = request.env['nexora.builder.workspace.version'].sudo().search(
                    [('session_id', '=', session.id)], 
                    order='version_number desc, id desc', 
                    limit=1
                )
            if not version:
                return self._error_response(404, "No workspace version found")

            # Parse JSON payloads safely to return as structured data
            component_tree_data = json.loads(version.component_tree_data or '{}')
            layout_data = json.loads(version.layout_data or '{}')
            theme_data = json.loads(version.theme_data or '{}')
            theme_data = self._ensure_canonical_theme(theme_data)

            can_undo = bool(version.parent_version_id)
            can_redo = bool(request.env['nexora.builder.workspace.version'].sudo().search_count([
                ('parent_version_id', '=', version.id),
                ('session_id', '=', session.id)
            ]))

            return self._success_response({
                'uuid': session.session_uuid,
                'version_uuid': version.version_uuid,
                'version_number': version.version_number,
                'component_tree_data': component_tree_data,
                'layout_data': layout_data,
                'theme_data': theme_data,
                'can_undo': can_undo,
                'can_redo': can_redo
            })
        except Exception as e:
            return self._error_response(500, str(e))

    @staticmethod
    def _ensure_canonical_theme(theme_data: dict) -> dict:
        """Phase 53: Ensure theme payload has canonical structure and defaults."""
        from odoo.addons.nexora_studio.services.generation.engines.theme_engine import (
            _PALETTE_FAMILIES, _derive_palette
        )
        if not isinstance(theme_data, dict):
            theme_data = {}
        result = dict(theme_data)
        palette_family = result.get('palette_family') or 'slate'
        if palette_family not in _PALETTE_FAMILIES:
            palette_family = 'slate'
        result['palette_family'] = palette_family

        default_palette = _derive_palette(palette_family)
        colors = dict(default_palette)
        if isinstance(result.get('colors'), dict):
            colors.update({k: v for k, v in result['colors'].items() if v})
        result['colors'] = colors

        result.setdefault('font_heading', default_palette.get('font_heading', 'Inter'))
        result.setdefault('font_body', default_palette.get('font_body', 'Inter'))
        result.setdefault('font_pair', 'grotesk_tech')
        result.setdefault('density', 'standard')
        result.setdefault('corner_style', 'soft')
        result.setdefault('depth_level', 'subtle')
        return result

    @http.route('/api/v1/sessions/<string:uuid>/composition/mutate', type='json', auth='user', methods=['POST'], csrf=False)
    def mutate_property(self, uuid, **kwargs):
        """Phase 50C: Bounded property mutation via canonical pipeline."""
        if not self._check_auth():
            return {'error': "Forbidden"}
            
        session = request.env['nexora.builder_session'].search([('session_uuid', '=', uuid)], limit=1)
        if not session:
            return {'error': "Session not found"}
            
        instance_id = kwargs.get('instance_id')
        property_name = kwargs.get('property')
        property_value = kwargs.get('value')
        
        if not instance_id or not property_name:
            return {'error': "Missing instance_id or property"}
            
        try:
            request.env['nexora.builder_session_service'].sudo().apply_property_mutation(
                session.sudo(), instance_id, property_name, property_value
            )
            return {'status': 'success'}
        except ValueError as ve:
            return {'error': str(ve)}
        except Exception as e:
            return {'error': str(e)}

    @http.route('/api/v1/sessions/<string:uuid>/composition/undo', type='json', auth='user', methods=['POST'], csrf=False)
    def undo_mutation(self, uuid, **kwargs):
        if not self._check_auth():
            return {'error': "Forbidden"}
            
        session = request.env['nexora.builder_session'].search([('session_uuid', '=', uuid)], limit=1)
        if not session:
            return {'error': "Session not found"}
            
        try:
            res = request.env['nexora.builder_session_service'].sudo().undo_mutation(session.sudo())
            return {'status': 'success'} if res else {'error': 'Undo unavailable'}
        except Exception as e:
            return {'error': str(e)}

    @http.route('/api/v1/sessions/<string:uuid>/composition/redo', type='json', auth='user', methods=['POST'], csrf=False)
    def redo_mutation(self, uuid, **kwargs):
        if not self._check_auth():
            return {'error': "Forbidden"}
            
        session = request.env['nexora.builder_session'].search([('session_uuid', '=', uuid)], limit=1)
        if not session:
            return {'error': "Session not found"}
            
        try:
            res = request.env['nexora.builder_session_service'].sudo().redo_mutation(session.sudo())
            return {'status': 'success'} if res else {'error': 'Redo unavailable'}
        except Exception as e:
            return {'error': str(e)}
