# -*- coding: utf-8 -*-
"""Phase 50A: Canonical Editable ComponentTree Foundation — Tests.

Re-written for Odoo TransactionCase to provide full integration environment
and exercise the CodeGenerationEngine materialization paths properly.
"""
from odoo.tests.common import TransactionCase, tagged
from odoo.addons.nexora_studio.services.generation.core.node_identity import derive_node_id, assign_stable_ids
from odoo.addons.nexora_studio.services.generation.core.editor_schema import (
    validate_editor_props, resolve_spacing_token, resolve_radius_token,
    resolve_shadow_token, resolve_color_ref, _sanitize_text
)
from odoo.addons.nexora_studio.services.generation.core.generation_context import (
    ComponentTree, WebsiteGenerationArtifact
)
from odoo.addons.nexora_studio.services.generation.engines.code_generation_engine import CodeGenerationEngine
import json
from copy import deepcopy

@tagged('post_install', '-at_install')
class TestPhase50AEditableTree(TransactionCase):

    # ===================================================================
    # 1. Node Identity Tests (Defect 1 Repair)
    # ===================================================================

    def test_deterministic_generation(self):
        """Same logical input produces identical ID."""
        id1 = derive_node_id('hero_section', 'hero', '/')
        id2 = derive_node_id('hero_section', 'hero', '/')
        self.assertEqual(id1, id2)

    def test_assign_stable_ids_preserves_existing_identity(self):
        """Phase 50A Defect 1 Fix: Ensure that assign_stable_ids preserves nexora_id 
        to maintain identity stability during component reorder or regeneration."""
        nodes = [
            {'component_id': 'card', 'metadata': {'semantic': 'feature'}, 'nexora_id': 'nx-111111111111'},
            {'component_id': 'card', 'metadata': {'semantic': 'feature'}, 'nexora_id': 'nx-222222222222'},
        ]
        
        # Reverse the array (e.g. user dragged the second feature to be first)
        swapped = [deepcopy(nodes[1]), deepcopy(nodes[0])]
        
        # Even though traversal order changed, the IDs must remain attached to the logical nodes!
        identified = assign_stable_ids(swapped)
        
        self.assertEqual(identified[0]['nexora_id'], 'nx-222222222222')
        self.assertEqual(identified[1]['nexora_id'], 'nx-111111111111')
        
    def test_assign_stable_ids_avoids_collisions_with_existing(self):
        nodes = [
            {'component_id': 'card', 'metadata': {'semantic': 'feature'}}, # new node without ID
            {'component_id': 'card', 'metadata': {'semantic': 'feature'}, 'nexora_id': 'nx-base-id'},
        ]
        identified = assign_stable_ids(nodes)
        
        # The new node gets a suffix because the base ID is already taken by the existing node
        self.assertTrue(identified[0]['nexora_id'].endswith('-1') or identified[0]['nexora_id'].endswith('-2'))
        self.assertEqual(identified[1]['nexora_id'], 'nx-base-id')

    # ===================================================================
    # 2. Code Generation Engine Materialization Tests (Defect 2 Repair)
    # ===================================================================

    def test_code_generation_materialization(self):
        """Phase 50A Defect 2 Fix: Ensure CodeGenerationEngine resolves editor_props and injects styles."""
        engine = CodeGenerationEngine()
        
        overrides = {'padding': '1rem', 'background': 'var(--color-primary)'}
        style_prop = engine._style_dict_to_jsx(overrides)
        self.assertEqual(style_prop, " style={{ padding: '1rem', background: 'var(--color-primary)' }}")
        
        section_ids = {'Hero': 'nx-123', 'Content': 'nx-456'}
        section_styles = {'Hero': style_prop}
        
        # Test _build_page_module
        page_code = engine._build_page_module(
            page_name='Home',
            modules=[],
            section_names=['Hero', 'Content'],
            section_ids=section_ids,
            section_styles=section_styles
        )
        
        # The Hero section should have both data-nexora-id and style!
        self.assertIn('<section data-nexora-id="nx-123" style={{ padding: \'1rem\', background: \'var(--color-primary)\' }}><Hero /></section>', page_code)
        # Content section has no styles but has an ID
        self.assertIn('<section data-nexora-id="nx-456"><Content /></section>', page_code)

    def test_resolve_editor_overrides(self):
        engine = CodeGenerationEngine()
        editor_props = {
            'layout': {'padding': 'spacing-md'},
            'appearance': {'background': 'primary', 'border_radius': 'radius-sm'}
        }
        theme_tokens = {
            'spacing': {'spacing-md': '1.5rem'},
            'radius': {'radius-sm': '0.5rem'}
        }
        palette = {'primary': '#112233'}
        
        style_dict = engine._resolve_editor_overrides(editor_props, theme_tokens, palette)
        
        self.assertEqual(style_dict.get('padding'), '1.5rem')
        self.assertEqual(style_dict.get('borderRadius'), '0.5rem')
        self.assertEqual(style_dict.get('backgroundColor'), 'var(--color-primary, #112233)')

    # ===================================================================
    # 3. Editor Property Schema and Context Tests
    # ===================================================================

    def test_empty_props_preserve_behavior(self):
        self.assertEqual(validate_editor_props(None), {})
        self.assertEqual(validate_editor_props({}), {})

    def test_valid_layout_props(self):
        props = {'layout': {'padding': 'spacing-md', 'align': 'center'}}
        result = validate_editor_props(props)
        self.assertEqual(result['layout']['padding'], 'spacing-md')
        self.assertEqual(result['layout']['align'], 'center')

    def test_content_text_sanitized(self):
        props = {'content': {'heading': 'Hello <script>alert(1)</script>'}}
        result = validate_editor_props(props)
        text = result['content']['heading']
        self.assertNotIn('<', text)
        self.assertNotIn('>', text)

    def test_editor_props_survive_artifact_evolve(self):
        props = {'nx-id1': {'appearance': {'background': 'primary'}}}
        tree = ComponentTree(nodes=[], editor_props=props)
        art = WebsiteGenerationArtifact()
        art = art.evolve(component_tree=tree)
        self.assertEqual(art.component_tree.editor_props, props)
        art2 = art.evolve(content=art.content)
        self.assertEqual(art2.component_tree.editor_props, props)

    def test_node_identity_and_editor_props_compose(self):
        """Nodes get nexora_id; editor_props reference those IDs."""
        nodes = [{'component_id': 'hero', 'metadata': {'semantic': 'hero'}}]
        identified = assign_stable_ids(nodes)
        nid = identified[0]['nexora_id']
        eprops = {nid: {'layout': {'padding': 'spacing-lg'}}}
        tree = ComponentTree(nodes=identified, editor_props=eprops)
        self.assertIn(tree.nodes[0]['nexora_id'], tree.editor_props)

    # ===================================================================
    # 4. Boundary and Security Tests
    # ===================================================================

    def test_ecommerce_separation(self):
        """Ensure no business/ecommerce fields exist in editor schema."""
        from odoo.addons.nexora_studio.services.generation.core.editor_schema import _CATEGORY_SCHEMA
        all_keys = set()
        for cat in _CATEGORY_SCHEMA.values():
            all_keys.update(cat.keys())
        business_terms = {'price', 'sku', 'inventory', 'product', 'order',
                          'customer', 'category', 'quantity', 'discount'}
        self.assertEqual(all_keys & business_terms, set())

    def test_production_boundary(self):
        """Ensure the generation engine doesn't inject editor UI concerns."""
        from odoo.addons.nexora_studio.services.generation.core import editor_schema
        source = open(editor_schema.__file__).read()
        for term in ('toolbar', 'selection_overlay', 'postMessage', 'editor_toolbar', 'EditorUI'):
            self.assertNotIn(term, source)
