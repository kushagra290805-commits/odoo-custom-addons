# Phase 51B Pre-Implementation Audit — Canvas Selection, Dimensions & Constrained Resize

## 1. Existing DOM / Component Mapping
The `CodeGenerationEngine` injects `data-nexora-id` directly into the outermost `<section>` wrapper of generated components.
- For LLM and pattern sections, it emits: `<section data-nexora-id="%s"%s><%s /></section>` (Lines 3818-3827).
- It maps ComponentTree nodes to DOM elements via the `_lookup_section_nexora_id()` method using exact `logical_name` UUIDs (Phase 50A repair) or legacy semantic fallbacks.
- The `editor_props` styles are materialized as inline React `style={{...}}` strings on this section wrapper.
- All elements with `data-nexora-id` are selectable.

## 2. Existing Layout Model & Dimensions
There are **no hardcoded pixel dimensions** or arbitrary `width`/`height` constraints in the generated components. Elements rely on standard document flow, flexbox, and grid systems.

## 3. Existing Editor Schema Capabilities
`editor_schema.py` exposes a heavily constrained `_CATEGORY_SCHEMA` for layout:
- `padding`: `VALID_SPACING_TOKENS` (e.g., `'spacing-md'`)
- `gap`: `VALID_SPACING_TOKENS`
- `max_width`: `VALID_WIDTH_MODES` (`'narrow'`, `'standard'`, `'wide'`, `'full'`)
- `align`: `VALID_ALIGNMENTS` (`'start'`, `'center'`, `'end'`)

There is **no arbitrary width or height** support. 

## 4. Theme / CSS Resolution
`ThemeEngine` provides the design tokens, but `CodeGenerationEngine._resolve_editor_overrides()` materializes them. 
For `max_width`, it resolves the semantic tokens to specific pixel strings:
- `narrow` → `'720px'`
- `standard` → `'1080px'`
- `wide` → `'1280px'`
- `full` → `'100%'`

## 5. Safe Semantic Resize Model
Any resize operation **must not introduce arbitrary pixel properties**. It must resolve a visual drag back to the nearest semantic token.

| Node type | Existing size semantics | Existing schema support | Safe resize operation |
|-----------|--------------------------|-------------------------|------------------------|
| **Section** | `max_width`, `padding`, `align` | `layout` category | Snap drag to nearest `max_width` token (`narrow`\|`standard`\|`wide`\|`full`) |
| **Text** | `max_width`, `align` | `layout.max_width` | Adjust `max_width` token based on bounding box. |
| **Card** | `padding` (flex grid driven) | `layout.padding` | Cannot safely resize in width; adjust padding token. |

## 6. Positioning Model
- Elements use **normal document flow**, Flexbox, and CSS Grid. 
- **Absolute positioning is strictly forbidden** as it breaks the semantic flow.
- Horizontal movement: Modifies `align` (`start`, `center`, `end`).
- Vertical movement: Maps to **reorder** mutations, changing the component tree sequence.

## 7. Responsive Implications
- Generated components are inherently responsive via `max-width` constraints and fluid grids. 
- Implementing fixed pixel widths via drag-and-drop would instantly destroy mobile layouts. Bounded semantic resize (snapping to `max_width` tokens) is the only responsive-safe approach.

## 8. Preview Overlay Integration Point
- `CodeGenerationEngine.py` (lines 3950-4020) currently injects an isolation script into the `index.html` stream (using `document.createElement('style')` and `window.addEventListener`).
- **Safest place for Resize Handles:** Add the resize handles via this injected editor-only script. It should append overlay `div`s absolute-positioned over the `getBoundingClientRect()` of the selected `data-nexora-id` element.
- This ensures production builds never contain editor overlays.

## 9. Required Backend Changes
**None.** 
The existing `editor_schema` (`max_width` tokens) and `apply_property_mutation` flow in `BuilderSessionService` are 100% sufficient. We do not need new properties.

## 10. Required Frontend Changes
1. **PreviewPanel.tsx / builderStore.ts:**
   - Listen for a new `ELEMENT_RESIZED` message from the iframe containing the target size.
   - Map the raw pixel width to the nearest `VALID_WIDTH_MODES` (`narrow`, `standard`, `wide`, `full`).
   - Emit standard `workspaceRepository.mutateComposition()` calling the existing `editor_props` API.
2. **CodeGenerationEngine Injected Script:**
   - On `SET_SELECTION`, inject resize handles on the selected DOM node.
   - Implement iframe-local drag-to-resize, emitting `ELEMENT_RESIZED` when finished.

## 11. Required Tests
- **Valid Resize:** Dragging beyond thresholds successfully maps to `narrow`/`wide` etc., and calls standard property mutation.
- **Identity Preservation:** Resize does not break canonical identity (using `test_identity_mutations.py`).
- **Responsive Preservation:** Output does not contain fixed `width: 932px`.
- **Production Cleanliness:** Compiled site has no resize handles.

## 12. Explicit List of Things That MUST NOT Be Implemented
1. A secondary rendering engine.
2. Absolute positioning (`top`, `left`, `absolute`).
3. Fixed pixel widths/heights stored in the database.
4. Drag-and-drop freeform canvas positioning.
5. DOM-only history tracking.

---

PHASE 51B AUDIT COMPLETE — RESIZE MODEL CONFIRMED
