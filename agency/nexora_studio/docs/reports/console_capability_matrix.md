# Console Capability Matrix

This matrix maps capabilities from the canonical backend (Odoo `nexora_studio` services/models) through the API boundary (FastAPI BFF) and into the Nexora Console frontend.

| Capability | Backend Owner | BFF Endpoint | Console UI | Status | Gap |
|------------|---------------|--------------|-------------|--------|-----|
| Authentication | `res.users` / xmlrpc `authenticate` | `POST /api/v1/auth/login` | `Login.tsx` | FULLY EXPOSED | - |
| Dashboard Stats | `dashboard_adapter.py` / multiple models | `GET /api/v1/dashboard` | `Dashboard.tsx` | FULLY EXPOSED | - |
| Session Creation | `BuilderSessionService.start_session()` | `POST /api/v1/sessions` | `Sessions.tsx` | FULLY EXPOSED | - |
| Session Status | `BuilderSession` (status/runtime_state) | `GET /api/v1/sessions/{id}` | `TopToolbar.tsx` | FULLY EXPOSED | - |
| Runtime Control | `BuilderSessionService` (run/pause/stop) | `POST /api/v1/sessions/{id}/(resume\|pause\|terminate)` | `TopToolbar.tsx` | FULLY EXPOSED | - |
| AI Generation | `GenerationOrchestrator` / `BuilderSessionService` | `POST /api/v1/sessions/{id}/planner/start` | `PlanningWorkspace.tsx` | FULLY EXPOSED | - |
| Workspace Files | `WorkspaceFileService` | `GET/POST/PUT/DELETE /api/v1/sessions/{id}/files` | `FileExplorer.tsx`, `EditorArea.tsx` | FULLY EXPOSED | - |
| Source Control | `GitService` | `GET/POST /api/v1/sessions/{id}/git/*` | `SourceControlPanel.tsx` | FULLY EXPOSED | - |
| Live Events (SSE) | `StreamingService` | `GET /nexora/stream/{id}` | `EventConsole.tsx`? | INCONSISTENT | SSE exposed on Odoo, BFF uses WS |
| Live Events (WS) | `SessionAdapter` (polling) | `WS /ws/events` | `RuntimeStatusPanel.tsx` | PARTIALLY EXPOSED | Hub exists, but relies on polling, not real-time SSE |
| Visual Editor Preview | `PreviewService` / `PreviewEngine` | `GET /api/v1/sessions/{id}/preview` | `PreviewPanel.tsx` | FULLY EXPOSED | - |
| Composition State | `BuilderWorkspaceVersion` / `ComponentTree` | MISSING IN BFF | `WorkspaceView.tsx` | BROKEN | Odoo exposes `/api/v1/sessions/{uuid}/composition`, BFF doesn't proxy/implement it |
| Canonical Mutation | `BuilderSessionService.apply_property_mutation` | MISSING IN BFF | `InspectorPanel.tsx`, `PreviewPanel.tsx` | BROKEN | Odoo exposes `/composition/mutate`, BFF doesn't proxy/implement it |
| Undo/Redo | `BuilderSessionService.revert_to_version` | MISSING IN BFF | `TopToolbar.tsx` | BROKEN | Odoo exposes `/composition/undo`, BFF doesn't proxy/implement it |
| Provider Connectivity | `ProviderManager` | `GET/POST /api/v1/providers` | `Settings.tsx` | FULLY EXPOSED | - |
| AI Job Queue | `ai_adapter.py` | `GET /api/v1/ai/jobs/running` | `AIOperations.tsx` | FULLY EXPOSED | - |
| Client Environments | `ClientEnvironmentService` | `GET/POST/DELETE /api/v1/client-environments/*` | *None active* | BACKEND ONLY | No UI route exposing this feature yet |
| Theme/Design Mut. | `ThemeEngine` / `DesignSystem` | None | None | BACKEND ONLY | Supported in engine, no canonical API or UI |
| Asset Management | `AssetEngine` | None | None | BACKEND ONLY | Supported in engine, no API/UI |
| Component Reorder | `BuilderSessionService` (drag-and-drop) | None | None | NOT ACTUALLY SUPPORTED | No structural mutation implemented in backend |
| Device Previews | `PreviewService` / `PreviewPanel` | - | None | NOT ACTUALLY SUPPORTED | No responsive breakpoint controls implemented |

### Justifications for Gaps:
- **Composition State / Canonical Mutation / Undo / Redo**: Status is **BROKEN**. Phase 50C and 50I introduced canonical endpoints directly in Odoo (`custom-addons/agency/nexora_studio/controllers/builder_session_api.py`), mapping to `/api/v1/sessions/<uuid>/composition`. However, the canonical boundary is the FastAPI BFF. `vite.config.ts` proxies all `/api` to the BFF (`127.0.0.1:8001`), and the BFF `routes.py` has *no definition* for the composition endpoints, resulting in a dead 404 gap.
- **Client Environments**: Status is **BACKEND ONLY**. The BFF exposes safe projections in `api/routes.py` (e.g. `/projects/{id}/environments`), but the Console UI has no screen to provision or manage these client deployments.
- **Live Events**: Status is **INCONSISTENT**. Odoo `streaming_controller.py` implements a real-time SSE endpoint (`/nexora/stream/<id>`), but the Console uses the BFF WebSocket `/ws/events` which resorts to 10-15s polling intervals to fetch system state rather than true real-time SSE streaming.
