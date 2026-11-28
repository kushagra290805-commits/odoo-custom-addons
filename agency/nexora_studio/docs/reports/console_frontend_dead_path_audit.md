# Console Frontend Dead Path Audit

This audit documents frontend code and components that are active in the repository but have been superseded, broken, or conceptually abandoned.

## 1. Dead Component Architectures

**1.1 `src/features/builder/components/*`**
- **Files Affected**: 
  - `BuilderCanvas.tsx`
  - `CanvasOverlay.tsx`
  - `CanvasRenderer.tsx`
  - `NodeRenderer.tsx`
  - `PropertyEditor.tsx`
  - `PropertyInspector.tsx`
- **Reason**: Prior to Phase 51A, there was an attempt to build a bespoke "Builder Workspace" using a custom local component tree representation. Phase 51A explicitly discarded this approach, enforcing the usage of `PreviewPanel.tsx` and the canonical Odoo generation pipeline for visual building. 
- **Status**: These files are completely isolated. `BuilderCanvas.tsx` is no longer imported by any active route or feature module. 
- **Action Required**: Delete the entire `src/features/builder` directory to reduce cognitive load and prevent accidental imports.

## 2. Broken Repositories

**2.1 `workspaceRepository.ts` (Partial)**
- **Methods Affected**: 
  - `getComposition`
  - `mutateComposition`
  - `undoComposition`
  - `redoComposition`
- **Reason**: The BFF is missing the proxy routes for these endpoints (see Architecture Contract Audit). While the code itself is functionally correct (assuming the BFF existed), its execution path is currently a guaranteed dead-end (404).
- **Status**: Broken / Blocked.
- **Action Required**: Fix the BFF routes (`backend/api/routes.py`).

## 3. Disconnected Views

**3.1 Client Environments View (Missing)**
- **Feature Gap**: The `ClientEnvironmentService` is fully functional and supported by `client_env_adapter.py` and `routes.py` in the BFF. However, there is no corresponding `ClientEnvironments.tsx` or management page in the Console UI.
- **Reason**: The UI feature was simply never built.
- **Status**: Inaccessible backend capability.
- **Action Required**: Create the UI feature module to complete the capability.
