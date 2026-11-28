# -*- coding: utf-8 -*-
import os
import tempfile
from pathlib import Path, PurePosixPath
from odoo import models, api, fields, _
from odoo.exceptions import AccessError, UserError

from .generation.core.workspace_adapter import WorkspaceAdapter

class WorkspaceFileService(models.AbstractModel):
    _name = 'nexora.workspace_file_service'
    _description = 'Workspace File System Service'

    MAX_FILE_SIZE = 10 * 1024 * 1024  # 10MB limit

    @api.model
    def _get_workspace_path(self, session_id):
        session = self.env['nexora.builder_session'].browse(session_id)
        if not session.exists():
            raise UserError(_("Session not found."))
        
        workspace = session.workspace_id
        if not workspace:
            raise UserError(_("No workspace linked to this session."))
            
        if workspace.status != 'ready' or not workspace.workspace_path:
            raise UserError(_("Workspace is not ready or path is missing."))
            
        path = workspace.workspace_path
        if not os.path.exists(path):
            try:
                os.makedirs(path, exist_ok=True)
            except Exception:
                raise UserError(_("Workspace directory could not be created."))
            
        return workspace.workspace_path

    @api.model
    def get_file_tree(self, session_id):
        try:
            base_path = self._get_workspace_path(session_id)
        except Exception as e:
            return {'status': 'error', 'error': str(e)}

        def _build_tree(dir_path, relative_to):
            tree = []
            try:
                for entry in os.scandir(dir_path):
                    if entry.name in ('.git', 'node_modules', '__pycache__', 'dist', 'build', '.odoo'):
                        continue
                    
                    rel_path = os.path.relpath(entry.path, relative_to)
                    # Convert Windows backslashes to forward slashes for DTO
                    rel_path = rel_path.replace('\\', '/')
                    
                    try:
                        stat = entry.stat()
                        size = stat.st_size if entry.is_file() else 0
                        modified = int(stat.st_mtime * 1000)
                    except OSError:
                        size = 0
                        modified = 0

                    node = {
                        'id': rel_path,
                        'name': entry.name,
                        'path': rel_path,
                        'type': 'folder' if entry.is_dir() else 'file',
                        'size': size,
                        'modifiedAt': modified
                    }
                    if entry.is_dir():
                        node['children'] = _build_tree(entry.path, relative_to)
                    tree.append(node)
            except PermissionError:
                pass
            
            return sorted(tree, key=lambda x: (x['type'] == 'file', x['name'].lower()))

        tree = _build_tree(base_path, base_path)
        return {'status': 'success', 'data': tree}

    @api.model
    def get_file_content(self, session_id, file_path):
        try:
            base_path = self._get_workspace_path(session_id)
        except Exception as e:
            return {'status': 'error', 'error': str(e)}

        full_path = os.path.abspath(os.path.join(base_path, file_path.replace('/', os.sep)))
        
        # Prevent path traversal
        if not full_path.startswith(os.path.abspath(base_path)):
            return {'status': 'error', 'error': 'Permission Denied: Path traversal detected'}

        if not os.path.exists(full_path):
            return {'status': 'error', 'error': 'File not found'}

        if not os.path.isfile(full_path):
            return {'status': 'error', 'error': 'Path is not a file'}

        size = os.path.getsize(full_path)
        if size > self.MAX_FILE_SIZE:
            return {'status': 'error', 'error': 'File exceeds maximum size limit of 10MB'}

        try:
            with open(full_path, 'r', encoding='utf-8') as f:
                content = f.read()
            return {
                'status': 'success',
                'data': {
                    'path': file_path,
                    'content': content,
                    'size': size,
                    'readonly': False
                }
            }
        except UnicodeDecodeError:
            return {'status': 'error', 'error': 'Unsupported encoding or binary file'}
        except Exception as e:
            return {'status': 'error', 'error': str(e)}

    @api.model
    def save_file_as_signed_in_user(self, session_id, file_path, content, expected_uid):
        # The authenticated Odoo session provides authority; expected_uid is a
        # mismatch check and must never select or elevate the acting user.
        if self.env.su or type(expected_uid) is not int or self.env.uid != expected_uid:
            raise AccessError(_("The signed-in user could not be verified."))
        is_developer = self.env.user.get_nexora_role(self.env.uid) == 'developer'
        if not self.env.user.active or (
                not is_developer and not self.env.user.has_group('base.group_user')):
            raise AccessError(_("An active Nexora Developer or internal user is required."))
        if (not isinstance(session_id, (list, tuple)) or len(session_id) != 1
                or type(session_id[0]) is not int or session_id[0] <= 0):
            raise AccessError(_("Session write access is required."))
        record = self.env['nexora.builder_session'].browse(session_id[0]).exists()
        if not record:
            raise AccessError(_("Session write access is required."))
        if not is_developer:
            record.check_access('write')
            return self.save_file(record.id, file_path, content)

        record.check_access('read')
        workspace = record.workspace_id
        if not workspace:
            raise AccessError(_("An active edit assignment for this workspace is required."))
        workspace.check_access('read')
        if not self._lock_assigned_developer_save(record.id, workspace.id):
            raise AccessError(_("An active edit assignment for this workspace is required."))
        return self._save_assigned_developer_file(record, workspace, file_path, content)

    @api.model
    def _lock_assigned_developer_save(self, session_id, workspace_id):
        # Odoo's model ACL remains read-only. This query only authorizes this
        # file operation under the actual authenticated UID. Hold shared locks
        # on the matching grant and its parents through the request transaction.
        self.env.flush_all()
        self.env.cr.execute("""
            SELECT 1
              FROM nexora_builder_session s
              JOIN nexora_workspace w ON w.id = s.workspace_id
              JOIN nexora_project p ON p.id = s.project_id
              JOIN nexora_developer_assignment a ON a.builder_session_id = s.id
              JOIN nexora_project_request r ON r.id = a.request_id AND r.project_id = p.id
             WHERE s.id = %s AND w.id = %s
               AND s.developer_id = %s AND a.developer_id = %s
               AND s.active AND s.closed_at IS NULL
               AND s.status IN ('draft', 'running', 'developer_review', 'testing', 'qa')
               AND w.active AND w.status = 'ready' AND w.workspace_path IS NOT NULL
               AND p.status = 'active' AND r.status NOT IN ('completed', 'rejected')
               AND a.status = 'active'
             FOR SHARE OF s, w, p, a, r
        """, (session_id, workspace_id, self.env.uid, self.env.uid))
        return bool(self.env.cr.fetchall())

    @api.model
    def _save_assigned_developer_file(self, record, workspace, file_path, content):
        # Save edits an existing file. File creation and the legacy writer
        # are separate operations and gain no additional permissions.
        if not isinstance(file_path, str) or not isinstance(content, str):
            return {'status': 'error', 'error': 'Invalid file or content'}
        parts = file_path.split('/')
        rel = PurePosixPath(file_path)
        if rel.is_absolute() or any(
                part.casefold() in ('', '.', '..', '.git') or part.endswith(('.', ' ')) or
                any(ord(c) < 32 or c in '<>:"|?*' or c == chr(92) for c in part)
                for part in parts):
            return {'status': 'error', 'error': 'Invalid workspace file path'}
        temporary = None
        try:
            payload = content.encode('utf-8')
            if len(payload) > self.MAX_FILE_SIZE:
                return {'status': 'error', 'error': 'File exceeds maximum size limit of 10MB'}
            adapter = WorkspaceAdapter(workspace.workspace_path)
            target = adapter._resolve(file_path)
            if target != adapter.root.joinpath(*parts) or not target.is_file():
                return {'status': 'error', 'error': 'Existing workspace file required'}
            with tempfile.NamedTemporaryFile(mode='wb', dir=target.parent,
                                            prefix='.nexora-save-', delete=False) as handle:
                temporary = Path(handle.name)
                handle.write(payload)
            os.chmod(temporary, target.stat().st_mode & 0o777)
            with self.env.cr.savepoint():
                # Record only this service-owned event. Odoo sudo preserves
                # create_uid; it does not grant the caller generic event access.
                self.env['nexora.runtime_event'].sudo().create({
                    'builder_session_id': record.id,
                    'runtime_type': 'session',
                    'event_type': 'file.saved',
                    'timestamp': fields.Datetime.now(),
                    'message': f"File saved: {file_path}",
                })
                self.env.flush_all()
                os.replace(temporary, target)
                temporary = None
        except (OSError, ValueError):
            return {'status': 'error', 'error': 'Could not save the workspace file'}
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
        return {'status': 'success'}

    @api.model
    def save_file(self, session_id, file_path, content):
        try:
            base_path = self._get_workspace_path(session_id)
            full_path = os.path.abspath(os.path.join(base_path, file_path.replace('/', os.sep)))
            if not full_path.startswith(os.path.abspath(base_path)):
                return {'status': 'error', 'error': 'Permission Denied: Path traversal detected'}

            if os.path.exists(full_path) and not os.path.isfile(full_path):
                return {'status': 'error', 'error': 'Cannot overwrite a directory with a file'}
            
            os.makedirs(os.path.dirname(full_path), exist_ok=True)
            with open(full_path, 'w', encoding='utf-8') as f:
                f.write(content)
                
            session = self.env['nexora.builder_session'].browse(session_id)
            self.env['nexora.builder_session_service']._emit_event(
                session, 'file.saved', f"File saved: {file_path}"
            )
            return {'status': 'success'}
        except Exception as e:
            return {'status': 'error', 'error': str(e)}

    @api.model
    def create_file(self, session_id, file_path):
        try:
            base_path = self._get_workspace_path(session_id)
            full_path = os.path.abspath(os.path.join(base_path, file_path.replace('/', os.sep)))
            if not full_path.startswith(os.path.abspath(base_path)):
                return {'status': 'error', 'error': 'Permission Denied: Path traversal detected'}

            if os.path.exists(full_path):
                return {'status': 'error', 'error': 'File already exists'}
            
            os.makedirs(os.path.dirname(full_path), exist_ok=True)
            
            with open(full_path, 'w', encoding='utf-8') as f:
                f.write('')
                
            session = self.env['nexora.builder_session'].browse(session_id)
            self.env['nexora.builder_session_service']._emit_event(
                session, 'file.created', f"File created: {file_path}"
            )
            return {'status': 'success'}
        except Exception as e:
            return {'status': 'error', 'error': str(e)}

    @api.model
    def create_folder(self, session_id, folder_path):
        try:
            base_path = self._get_workspace_path(session_id)
            full_path = os.path.abspath(os.path.join(base_path, folder_path.replace('/', os.sep)))
            if not full_path.startswith(os.path.abspath(base_path)):
                return {'status': 'error', 'error': 'Permission Denied: Path traversal detected'}

            if os.path.exists(full_path):
                return {'status': 'error', 'error': 'Folder already exists'}
            
            os.makedirs(full_path, exist_ok=True)
                
            session = self.env['nexora.builder_session'].browse(session_id)
            self.env['nexora.builder_session_service']._emit_event(
                session, 'folder.created', f"Folder created: {folder_path}"
            )
            return {'status': 'success'}
        except Exception as e:
            return {'status': 'error', 'error': str(e)}

    @api.model
    def delete_node(self, session_id, node_path):
        try:
            import shutil
            base_path = self._get_workspace_path(session_id)
            full_path = os.path.abspath(os.path.join(base_path, node_path.replace('/', os.sep)))
            if not full_path.startswith(os.path.abspath(base_path)):
                return {'status': 'error', 'error': 'Permission Denied: Path traversal detected'}
                
            if full_path == os.path.abspath(base_path):
                return {'status': 'error', 'error': 'Cannot delete workspace root'}

            if not os.path.exists(full_path):
                return {'status': 'error', 'error': 'Not found'}
            
            is_folder = os.path.isdir(full_path)
            if is_folder:
                shutil.rmtree(full_path)
            else:
                os.remove(full_path)
                
            session = self.env['nexora.builder_session'].browse(session_id)
            event_type = 'folder.deleted' if is_folder else 'file.deleted'
            self.env['nexora.builder_session_service']._emit_event(
                session, event_type, f"Deleted: {node_path}"
            )
            return {'status': 'success'}
        except Exception as e:
            return {'status': 'error', 'error': str(e)}

    @api.model
    def rename_node(self, session_id, old_path, new_path):
        try:
            base_path = self._get_workspace_path(session_id)
            old_full = os.path.abspath(os.path.join(base_path, old_path.replace('/', os.sep)))
            new_full = os.path.abspath(os.path.join(base_path, new_path.replace('/', os.sep)))
            
            if not old_full.startswith(os.path.abspath(base_path)) or not new_full.startswith(os.path.abspath(base_path)):
                return {'status': 'error', 'error': 'Permission Denied: Path traversal detected'}
                
            if old_full == os.path.abspath(base_path):
                return {'status': 'error', 'error': 'Cannot rename workspace root'}

            if not os.path.exists(old_full):
                return {'status': 'error', 'error': 'Source not found'}
                
            if os.path.exists(new_full):
                return {'status': 'error', 'error': 'Destination already exists'}
            
            is_folder = os.path.isdir(old_full)
            os.rename(old_full, new_full)
                
            session = self.env['nexora.builder_session'].browse(session_id)
            event_type = 'folder.renamed' if is_folder else 'file.renamed'
            self.env['nexora.builder_session_service']._emit_event(
                session, event_type, f"Renamed: {old_path} -> {new_path}"
            )
            return {'status': 'success'}
        except Exception as e:
            return {'status': 'error', 'error': str(e)}
