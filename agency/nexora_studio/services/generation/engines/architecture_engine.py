import logging
from typing import Any
from odoo.addons.nexora_studio.services.generation.engines.base_engine import BaseGenerationEngine, EngineExecutionResult
from odoo.addons.nexora_studio.services.generation.core.generation_context import WebsiteGenerationArtifact, ArchitectureModel

_logger = logging.getLogger(__name__)

class ArchitectureEngine(BaseGenerationEngine):
    def execute(self, artifact: WebsiteGenerationArtifact, runtime: 'GenerationRuntime') -> EngineExecutionResult:
        _logger.info("Executing ArchitectureEngine (Validating and Normalizing upstream modular blueprint)...")
        
        # 1. Consume Canonical Modular Blueprint
        modular_blueprint_dict = artifact.generation_metadata.get("modular_blueprint")
        if not modular_blueprint_dict:
            _logger.error("Modular WebsiteBlueprint missing from generation_metadata. Upstream PlanningEngine failed.")
            return EngineExecutionResult(success=False, artifact=artifact, metadata={}, error="Missing modular blueprint")
            
        try:
            layout_bp = modular_blueprint_dict.get("layout", {})
            technology_bp = modular_blueprint_dict.get("technology", {})
            design_bp = modular_blueprint_dict.get("design", {})
            
            layout_strategy = layout_bp.get("strategy", "grid")
            hierarchy = layout_bp.get("hierarchy", ["/"])
            
            # 2. Deterministic Responsive Behavior derived from modular_blueprint
            responsive_behavior = {
                "mobile": "stack",
                "tablet": "wrap",
                "desktop": "grid_or_flex" if layout_strategy in ["grid", "bento"] else "block",
                "breakpoints": {
                    "sm": "640px",
                    "md": "768px",
                    "lg": "1024px",
                    "xl": "1280px"
                }
            }
            
            # 3. Design System Boundaries
            tech_stack = technology_bp.get("allowed_stacks", [])
            design_system = " + ".join(tech_stack) if tech_stack else "TailwindCSS + React"
            
            # 4. Component Hierarchy (Normalized from flat route hierarchy)
            component_hierarchy = {}
            relationships = []

            # Phase 47.24 (ADR-0076): page sections come from the selected
            # page pattern (composition metadata selected deterministically
            # by PlanningEngine). Home page receives the pattern's home
            # composition; secondary pages the lighter composition. Absent
            # pattern -> unchanged ['Hero', 'Content'] placeholder.
            from odoo.addons.nexora_studio.services.design.page_patterns import pattern_sections
            page_pattern = artifact.generation_metadata.get("page_pattern")

            # Track if pattern changed to know when to rebuild layout
            last_pattern = artifact.generation_metadata.get("architecture_last_pattern")
            pattern_changed = last_pattern != (page_pattern or {}).get("id")

            # Root layout wrapper
            component_hierarchy["layout_root"] = {
                "type": "wrapper",
                "children": ["site_header", "page_content", "site_footer"]
            }

            import uuid
            existing_hierarchy = getattr(artifact.architecture, "component_hierarchy", {}) or {}

            for path in hierarchy:
                # Handle layout_root which may be in hierarchy
                if path == "layout_root": continue
                page_id = f"page_{path.replace('/', '_').strip('_') or 'home'}"

                existing_page = existing_hierarchy.get(page_id)
                # We always reconcile the new desired pattern sections against the existing page layout
                # to preserve canonical identity across additions, deletions, duplications, and reordering.

                # Phase 47.40: page-purpose-aware composition — secondary
                # pages resolve their section sequence from the pattern's
                # secondary_pages table by route purpose (deterministic;
                # the pattern catalog remains the composition owner).
                sections = pattern_sections(page_pattern, is_home=(path == '/'),
                                            path=path)

                # Phase 47.36: capability-aware lead binding. When the
                # Phase 47.32 Project Capability Contract includes 'leads',
                # the contact page composes the native ContactForm organism
                # (deterministically bound to POST /api/v1/client/leads by
                # CodeGenerationEngine). Composition metadata stays
                # capability-driven and platform-owned — static projects
                # and other pages are unchanged.
                capabilities = list(
                    getattr(artifact.requirements, 'capabilities', None) or [])
                has_booking_lead = any(c in capabilities for c in ('leads', 'bookings', 'appointments', 'contacts'))
                is_contact_or_booking = path in ('/contact', '/appointment', '/booking')
                if is_contact_or_booking and has_booking_lead and 'ContactForm' not in sections:
                    sections = sections + ['ContactForm']

                # Phase 50A: Structural Instance Reconciliation
                section_instances = []
                if existing_page and existing_page.get("section_instances"):
                    old_sections = existing_page.get("sections", [])
                    old_instances = existing_page.get("section_instances", [])
                    
                    # Group available existing IDs by section type
                    from collections import defaultdict
                    available_instances = defaultdict(list)
                    for sec, inst in zip(old_sections, old_instances):
                        available_instances[sec].append(inst)
                        
                    for sec in sections:
                        if available_instances[sec]:
                            # Pop the first available existing ID for this section type
                            section_instances.append(available_instances[sec].pop(0))
                        else:
                            # Generate a brand new ID for newly inserted instances
                            section_instances.append(f"inst_{str(uuid.uuid4())[:12]}")
                else:
                    section_instances = [f"inst_{str(uuid.uuid4())[:12]}" for _ in sections]

                component_hierarchy[page_id] = {
                    "type": "page",
                    "path": path,
                    "sections": sections,
                    "section_instances": section_instances
                }
                relationships.append({
                    "from": "layout_root",
                    "to": page_id,
                    "type": "contains"
                })

            model = ArchitectureModel(
                layout_strategy=layout_strategy,
                responsive_behavior=responsive_behavior,
                design_system=design_system,
                component_hierarchy=component_hierarchy,
                relationships=relationships
            )
            pattern_meta = {
                "architecture_normalized": True,
                "page_pattern": (page_pattern or {}).get("id"),
                "architecture_last_pattern": (page_pattern or {}).get("id"),
            }
            return EngineExecutionResult(success=True, artifact=artifact.evolve(architecture=model), metadata=pattern_meta, error=None)
            
        except Exception as e:
            _logger.error(f"ArchitectureEngine failed to normalize modular blueprint: {str(e)}", exc_info=True)
            return EngineExecutionResult(success=False, artifact=artifact, metadata={}, error=f"Architecture normalization failed: {str(e)}")
