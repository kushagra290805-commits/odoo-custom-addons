import logging
from copy import deepcopy
from dataclasses import replace
from odoo.addons.nexora_studio.services.generation.engines.base_engine import BaseGenerationEngine, EngineExecutionResult
from odoo.addons.nexora_studio.services.generation.core.generation_context import (
    WebsiteGenerationArtifact, ValidationReport, PreviewArtifacts,
)
from odoo.addons.nexora_studio.services.generation.core.review_diagnostics import artifact_identity

_logger = logging.getLogger(__name__)

class OptimizationEngine(BaseGenerationEngine):
    def execute(self, artifact: WebsiteGenerationArtifact, runtime: 'GenerationRuntime') -> EngineExecutionResult:
        _logger.info("Executing OptimizationEngine (before workspace materialization)...")

        # Frozen dataclasses still contain mutable dictionaries/lists. These
        # structures belong to the caller/checkpoint until explicitly copied.
        tree = deepcopy(artifact.component_tree)
        assets = deepcopy(artifact.assets)
        content = deepcopy(artifact.content)
        
        # 1. Asset Deduplication (first entry per ID)
        unique_images = {}
        for img in assets.images:
            if img["id"] not in unique_images:
                unique_images[img["id"]] = img
                
        unique_icons = {}
        for icon in assets.icons:
            if icon["id"] not in unique_icons:
                unique_icons[icon["id"]] = icon
                
        # 2. Dependency Pruning & Import Optimization
        actual_deps = set()
        for node in tree.nodes:
            code = node.get("code", "")
            if "lucide-react" in code: actual_deps.add("lucide-react")
            if "framer-motion" in code: actual_deps.add("framer-motion")
            if "tailwind" in code: actual_deps.add("tailwindcss")
            actual_deps.add("react")
            actual_deps.add("react-dom")
            
        # 3. Component Consolidation & Unused Removal
        used_components = set()
        for node in tree.nodes:
            used_components.add(node["component_id"])
            
        pruned_nodes = [n for n in tree.nodes if n["component_id"] in used_components]
        
        # 4. Metadata cleanup (Remove null/empty metadata fields)
        cleaned_content_pages = {}
        for path, page_data in content.pages.items():
            cleaned_metadata = {k:v for k,v in page_data.get("metadata", {}).items() if v}
            page_data["metadata"] = cleaned_metadata
            cleaned_content_pages[path] = page_data
            
        # 5. Modify Context
        optimized_tree = replace(tree, nodes=pruned_nodes, dependencies=sorted(actual_deps))
        optimized_assets = replace(assets, images=list(unique_images.values()), icons=list(unique_icons.values()))
        optimized_content = replace(content, pages=cleaned_content_pages)
        optimized_artifact = artifact.evolve(
            component_tree=optimized_tree, assets=optimized_assets, content=optimized_content,
        )
        invalidated_evidence = {}
        if artifact_identity(optimized_artifact) != artifact_identity(artifact):
            # A changed artifact has no current build/preview/browser evidence.
            # Discard the old stamps; only the real downstream owners may
            # produce replacements. Never reassign an old observation to it.
            metadata = dict(artifact.generation_metadata)
            metadata.pop('rendered_artifact_identity', None)
            metadata.pop('rendered_files_identity', None)
            optimized_artifact = optimized_artifact.evolve(
                validation=ValidationReport(), previews=PreviewArtifacts(),
                generation_metadata=metadata,
            )
            # Pipeline metadata is merged, so clear its previous observation
            # projections as well as the artifact-owned reports above.
            invalidated_evidence = {key: {} for key in (
                'build_acceptance', 'browser_validation', 'final_acceptance', 'preview_runtime',
            )}
        
        bundle_size = len(str(optimized_tree.nodes)) + len(str(optimized_assets.images))
        _logger.info(f"Optimization complete. Est bundle size: {bundle_size / 1024:.2f} KB")

        # 6. Ensure no ORM linkage
        # DB persistence of the optimized state is handled by the pipeline/coordinator.
        _logger.info("Optimization complete, delegating persistence to runtime coordinator.")

        return EngineExecutionResult(
            success=True,
            artifact=optimized_artifact,
            metadata={"bundle_size_kb": round(bundle_size / 1024, 2), **invalidated_evidence},
            error=None
        )
