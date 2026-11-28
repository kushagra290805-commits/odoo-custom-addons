# Console UX Audit

This audit evaluates the Nexora Console for missing or unintuitive feedback loops that reduce operational visibility.

## 1. Muted Operations / Missing Feedback

**1.1. Workspace Mutation Feedback**
- **Issue**: When a mutation is triggered via `InspectorPanel.tsx`, the UI sets `pending = true` but fails to provide a robust indication of a successful visual rebuild. The user expects to see the new layout snap into place, but there is no explicit "Rebuilding preview..." state overlay on the `PreviewPanel`.
- **Recommendation**: Add a translucent spinner over the PreviewPanel when `mutationPending` is true.

**1.2. Undo / Redo Visibility**
- **Issue**: The `TopToolbar.tsx` contains the Undo and Redo buttons, but their state relies solely on a disabled attribute. When a user clicks Undo, the UI re-fetches the composition, but there's no visual toast confirming "Reverted to previous version."
- **Recommendation**: Integrate `toast.success('Mutation reverted')` into the `onUndo` / `onRedo` handler chains within `BuilderWorkspace.tsx`.

## 2. Inconsistent Error Boundaries

**2.1. Unhandled 404s in Workspace Repository**
- **Issue**: Due to the missing BFF proxy for `/api/v1/sessions/{id}/composition/mutate`, the `apiClient` receives a `404 Not Found`. The `mapErrorState` correctly maps `404` to `NOT_FOUND`, but the UI throws this as a generic `WorkspaceError` which `InspectorPanel` displays as "Mutation failed" or similar. It doesn't explain *why* it failed.
- **Recommendation**: Improve the global Axios interceptor (`api/client.ts`) or `WorkspaceError` to provide more context when a canonical route is missing, rather than generic error swallowing.

## 3. Disconnected System Health

**3.1. Background Task Visibility**
- **Issue**: `TopToolbar` shows the current `runtimeState` (e.g. `running`), but the console relies on `/ws/events` polling to fetch this state every 10-15 seconds. If a runtime crashes silently on the backend, the user won't know for up to 15 seconds.
- **Recommendation**: Integrate true SSE (Server-Sent Events) from Odoo's `streaming_controller.py` to immediately reflect `ERROR` states in the UI.

## 4. Unintuitive Navigational Flows

**4.1. No Client Environment Provisioning**
- **Issue**: The Console has routes to manage `projects`, `sessions`, and `ai_jobs`, but there is no page or modal to manage Client Environments.
- **Recommendation**: Add an "Environments" tab to the Project details view, exposing the `ClientEnvironmentService` endpoints.
