# Phase 52B: Console UX & Capability Foundation Audit

## Executive Summary
This audit evaluated the active Nexora Console UI against proven Phase 52A backend capabilities (BFF, Canonical Workspace, Odoo Session adapter). 
The core question was: **"Can an operator understand what Nexora is doing, what state it is in, what action is available, and whether the action succeeded?"**

**Conclusion:** The Console has a functional but fractured projection of state. The capabilities work natively against the backend, but duplicate state management (legacy client-side logic vs BFF logic) and overlapping UI layers obscure the actual system state from the operator.

## Audit Areas

### 1. Global Navigation
- **Observation:** `WorkspaceView.tsx` wraps the session load via React Query. Global breadcrumbs exist in `TopToolbar`.
- **Gaps:** Session load errors are grouped into a generic "Session Not Found" view, even for 403 Forbidden scenarios.
- **Recommendation:** Keep current layout but expose granular HTTP error reasons.

### 2. Builder State Visibility
- **Observation:** State is divided into Pipeline Status (`session.status`), Runtime State (`session.runtimeState`), and Runtime Health.
- **Gaps:** `TopToolbar` and `RuntimeStatusPanel` duplicate the rendering of this information. The UI hardcodes "PostgreSQL, Redis" in the status panel, which is misleading.
- **Recommendation:** Consolidate runtime visibility into the `TopToolbar` and remove the duplicate `RuntimeStatusPanel`.

### 3. Mutation Feedback
- **Observation:** `InspectorPanel` handles property mutations with disabled fields and a `Loader2` spinner.
- **Gaps:** Success is implicit. Upon failure, a global `toast` AND a local `AlertCircle` are both rendered, creating duplicate error messages.
- **Recommendation:** Implement a subtle "Saved" checkmark and remove duplicate error reporting.

### 4. Undo/Redo UX
- **Observation:** The backend correctly supplies `canUndo` and `canRedo` flags. 
- **Gaps:** `builderStore.ts` retains a legacy `undoStack` and `redoStack` storing `ICommand` arrays. These are unused client-side duplicates of the canonical backend history.
- **Recommendation:** Strip legacy undo/redo state from `builderStore.ts`. Add tooltips to the UI buttons showing the targeted action.

### 5. Inspector UX
- **Observation:** Layout and Appearance properties auto-apply. Content properties (Heading, Body) correctly use an explicit Apply/Cancel draft pattern.
- **Gaps:** Unsaved content drafts are lost silently if the user navigates away.
- **Recommendation:** Keep the Apply/Cancel pattern, but add "Unsaved Changes" global alerts if the draft is dirty.

### 6. Visual Canvas UX
- **Observation:** `PreviewPanel` syncs selection bidirectionally via `postMessage`.
- **Gaps:** Empty states for "stopped" environments are clear, but "Starting" and "Running" lack distinct visual transition clarity until the iframe fully loads.
- **Recommendation:** No new complex overlay UI is needed; rely on iframe for bounding boxes.

### 7. Code / Visual Mode
- **Observation:** Uses CSS `display: none` to toggle views.
- **Gaps:** Split pane functionality is missing, though the DOM supports it.
- **Recommendation:** Keep CSS toggling to preserve iframe lifecycle.

### 8. Error UX
- **Observation:** Handled centrally in `apiClient` via `react-hot-toast`.
- **Gaps:** Duplicate mappings between Axios interceptor toasts and local try/catch blocks (e.g. `InspectorPanel`).
- **Recommendation:** Unify error boundaries.

### 9. UI Primitives
- **Observation:** `Badge`, `Button`, and `lucide-react` icons are used consistently.
- **Recommendation:** Continue using these; no new libraries required.

### 10. Duplicate State Logic (Critical Finding)
- **Observation:** `builderStore.ts` is storing `activeDocument`, `clipboard`, and history stacks, which conflicts with the canonical `workspaceRepository` fetching `Composition` data from the BFF.
- **Recommendation:** Deprecate or strip `activeDocument` and `history` from `useBuilderStore` to ensure single-source-of-truth from the BFF.

### 11. Capability Discoverability
- **Observation:** AI Assistant (`AIAssistantPanel`) effectively uses WebSocket events for progress streaming.
- **Recommendation:** Visual indicators for AI-driven modifications need to be clearer (e.g., a global pulse when AI is changing files).

## Architectural Mandate Check
- The Console does **not** communicate directly with Odoo. The BFF is the sole boundary. (PASS)
- No new libraries were introduced. (PASS)
