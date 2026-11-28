# Console Capability Roadmap

This document outlines the priority integration work for the Nexora Console based on the capabilities already supported by the backend. Order is determined by architectural dependency and implementation readiness.

## TIER 1 — Existing backend capability with missing/poor Console exposure
These are critical breakages where the backend supports the operation, but the Console architecture contract fails to connect it.

1. **Proxy Canonical Composition & Mutation APIs via BFF**
   - **Backend Support**: FULLY EXPOSED in Odoo (`builder_session_api.py`).
   - **Frontend Support**: BROKEN (`workspaceRepository.ts` attempts to call endpoints not registered in the BFF).
   - **Files**: `nexora-console/backend/api/routes.py`
   - **Owner**: SessionAdapter / BuilderSessionService
   - **Implementation**: Add `/sessions/{id}/composition`, `/composition/mutate`, `/composition/undo`, and `/composition/redo` to the FastAPI `routes.py`, delegating directly to Odoo via `get_odoo_client()`.
   - **Dependencies**: None.
   - **Risks**: None. Connects the frozen 50C–50I phases to the UI.

2. **Client Environment Management UI**
   - **Backend Support**: FULLY EXPOSED in BFF (`client_env_adapter.py`, `routes.py`).
   - **Frontend Support**: BACKEND ONLY.
   - **Implementation**: Create a frontend view (e.g. `ClientEnvironments.tsx` under `features/projects`) that consumes the existing `GET/POST/DELETE /api/v1/client-environments` routes to list and provision environments for a project.
   - **Dependencies**: None.

## TIER 2 — Existing Console capability needing UX/feedback improvements
These workflows exist but lack clarity, status, or error-handling.

1. **Generation Event Feed Synchronization**
   - **Backend Support**: `streaming_controller.py` SSE endpoint vs `ws.py` WebSocket.
   - **Frontend Support**: INCONSISTENT.
   - **Implementation**: Currently, the Console uses `/ws/events` polling. A real SSE client should be integrated in the frontend to consume the Odoo `/nexora/stream/{id}` feed during active generation to provide true real-time feedback without polling.

2. **Mutation Loading and Error States**
   - **Frontend Support**: INCONSISTENT.
   - **Implementation**: Enhance the `InspectorPanel.tsx` visual feedback. Ensure `pending` states disable controls globally during canonical mutations, and clearly display backend rejection errors (e.g. "Invalid max_width token") using existing `AlertCircle` primitives.

## TIER 3 — Existing backend capability requiring a small frontend integration
Small integrations of existing logic.

1. **Theme / Brand Controls in Visual Editor**
   - **Backend Support**: `ThemeEngine` exists.
   - **Frontend Support**: BACKEND ONLY.
   - **Implementation**: Expose a basic Theme UI tab alongside the Inspector that pushes canonical global layout variables to the builder session.

## TIER 4 — Backend capability gaps that genuinely require backend implementation
1. **Structural Manipulation (Drag-and-Drop, Reorder, Delete)**
   - **Backend Support**: NOT ACTUALLY SUPPORTED.
   - **Frontend Support**: NOT ACTUALLY SUPPORTED.
   - **Implementation**: The backend `BuilderSessionService` requires actual structural array mutation logic for `component_tree` nodes before the frontend can dispatch `MOVE_UP`, `MOVE_DOWN`, or `DELETE` events.

## TIER 5 — Future features that should NOT be implemented yet
1. **Responsive Viewports / Breakpoint Overrides**
2. **Component/Provider Insertion Dialog**
3. **Multi-selection / Copy / Paste**
