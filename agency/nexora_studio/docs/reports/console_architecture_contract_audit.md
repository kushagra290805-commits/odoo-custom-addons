# Console Architecture Contract Audit

This document verifies the operational flow between the Nexora Console frontend, the FastAPI Backend-for-Frontend (BFF), and the canonical Odoo backend.

## The Canonical Contract (ADR-0082)
The rule: `Console Frontend → FastAPI BFF (port 8001) → Odoo Backend (port 8069)`
The BFF acts as a strict headless boundary. Frontend applications MUST NOT communicate directly with Odoo. 

## Audit Findings

### 1. The Composition Contract Breach (CRITICAL)
- **Observation**: Phases 50C and 50I implemented canonical mutation and history endpoints directly in Odoo (`builder_session_api.py`), mapped to:
  - `GET /api/v1/sessions/<uuid>/composition`
  - `POST /api/v1/sessions/<uuid>/composition/mutate`
  - `POST /api/v1/sessions/<uuid>/composition/undo`
  - `POST /api/v1/sessions/<uuid>/composition/redo`
- **Frontend Action**: `src/repositories/workspaceRepository.ts` uses `apiClient` (proxied to `:8001`) to hit these routes.
- **BFF State**: `backend/api/routes.py` DOES NOT define these routes.
- **Result**: The BFF responds with `404 Not Found`. The UI mutation pipeline fails immediately. 
- **Violation**: The backend capability exists, the frontend requests it, but the BFF fails its duty as a proxy, breaking the contract.

### 2. Live Events Contract Violation (INCONSISTENT)
- **Observation**: Odoo provides `streaming_controller.py` exposing `/nexora/stream/<uuid>` via Server-Sent Events (SSE). 
- **Frontend Action**: The frontend uses `ws://` connections to `/ws/events`.
- **BFF State**: `backend/api/ws.py` implements a polling architecture that fetches data from Odoo every 10-15 seconds and broadcasts it over WebSockets.
- **Result**: The real-time streaming capability of Odoo is ignored in favor of a synthetic polling loop within the BFF.
- **Recommendation**: Redesign the BFF to proxy or bridge the SSE feed directly to the frontend to honor the canonical real-time stream.

### 3. Client Environment Credentials Separation (VERIFIED)
- **Observation**: The BFF `client_routes.py` successfully isolates `nex_cli_*` API tokens from the standard JWT authentication mechanism.
- **Result**: The agency console cannot accidentally access client-specific APIs and vice versa. The contract holds.

## Action Items
1. **Patch `backend/api/routes.py`**: Immediately implement the composition routes in the BFF and proxy them via `get_odoo_client()`. This will instantly resolve the broken Phase 50/51 workflows.
