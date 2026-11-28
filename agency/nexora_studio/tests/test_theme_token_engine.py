# -*- coding: utf-8 -*-
"""
Test Theme Token Engine & Canonical Materialization.

Verifies:
1. Canonical vocabularies in ThemeEngine (palettes, fonts, pairs, scales).
2. CSS token emission through ReactRenderingProvider for theme variables.
3. Controller-level canonical default generation (_ensure_canonical_theme).
4. Validation invariants for hex colors, font names, palettes, and scales.
"""
import unittest
import sys
import os
import json
import re

sys.path.append("D:\\ODOO\\community\\odoo")
import odoo
import odoo.addons
odoo.addons.__path__.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..')))

from odoo.addons.nexora_studio.services.design.render_domain import RenderToken
from odoo.addons.nexora_studio.services.design.providers.react_provider import ReactRenderingProvider
from odoo.addons.nexora_studio.services.generation.engines.theme_engine import (
    _PALETTE_FAMILIES, _WEBFONT_FAMILIES, _FONT_PAIRS, _DENSITY_SCALES, _CORNER_SCALES, _DEPTH_SCALES
)
from odoo.addons.nexora_studio.controllers.builder_session_api import BuilderSessionAPI
_ensure_canonical_theme = BuilderSessionAPI._ensure_canonical_theme


class TestThemeTokenEngine(unittest.TestCase):

    def setUp(self):
        self.provider = ReactRenderingProvider()

    def test_01_canonical_vocabularies_exist(self):
        """Verify all canonical theme options are defined and populated."""
        self.assertIn('slate', _PALETTE_FAMILIES)
        self.assertIn('warm_stone', _PALETTE_FAMILIES)
        self.assertIn('ink_champagne', _PALETTE_FAMILIES)
        self.assertIn('dark_neon', _PALETTE_FAMILIES)
        self.assertIn('deep_indigo', _PALETTE_FAMILIES)

        # Webfonts
        self.assertIn('Inter', _WEBFONT_FAMILIES)
        self.assertIn('Space Grotesk', _WEBFONT_FAMILIES)
        self.assertIn('Playfair Display', _WEBFONT_FAMILIES)

        # Scales
        self.assertIn('standard', _DENSITY_SCALES)
        self.assertIn('soft', _CORNER_SCALES)
        self.assertIn('subtle', _DEPTH_SCALES)

    def test_02_ensure_canonical_theme_defaults(self):
        """Verify _ensure_canonical_theme produces complete default theme structure when empty."""
        theme = _ensure_canonical_theme(None)
        self.assertEqual(theme['palette_family'], 'slate')
        self.assertIn('primary', theme['colors'])
        self.assertIn('background', theme['colors'])
        self.assertEqual(theme['font_heading'], 'Space Grotesk')
        self.assertEqual(theme['font_body'], 'Inter')
        self.assertEqual(theme['density'], 'standard')
        self.assertEqual(theme['corner_style'], 'soft')
        self.assertEqual(theme['depth_level'], 'subtle')

    def test_03_ensure_canonical_theme_merges_partial(self):
        """Verify _ensure_canonical_theme preserves existing values and fills in missing."""
        partial = json.dumps({
            "palette_family": "warm_stone",
            "colors": {"primary": "#8A5A2B"}
        })
        theme = _ensure_canonical_theme(json.loads(partial))
        self.assertEqual(theme['palette_family'], 'warm_stone')
        self.assertEqual(theme['colors']['primary'], '#8A5A2B')
        self.assertIn('background', theme['colors'])
        self.assertEqual(theme['density'], 'standard')

    def test_04_hex_color_validation(self):
        """Verify hex color regex checks valid 3-digit and 6-digit hex codes."""
        hex_pattern = re.compile(r'^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$')
        self.assertTrue(hex_pattern.match('#FFF'))
        self.assertTrue(hex_pattern.match('#3B82F6'))
        self.assertTrue(hex_pattern.match('#1a202c'))
        self.assertFalse(hex_pattern.match('red'))
        self.assertFalse(hex_pattern.match('#12345'))
        self.assertFalse(hex_pattern.match('#1234567'))
        self.assertFalse(hex_pattern.match('123456'))

    def test_05_materialize_css_tokens(self):
        """Verify synthesized RenderToken list emits expected CSS custom properties."""
        tokens = [
            RenderToken(name='primary', token_type='color', value='#3B82F6', category='brand'),
            RenderToken(name='secondary', token_type='color', value='#64748B', category='brand'),
            RenderToken(name='accent', token_type='color', value='#06B6D4', category='brand'),
            RenderToken(name='background', token_type='color', value='#FFFFFF', category='brand'),
            RenderToken(name='surface', token_type='color', value='#F8FAFC', category='brand'),
            RenderToken(name='heading', token_type='font', value="'Inter', system-ui, sans-serif", category='typography'),
            RenderToken(name='body', token_type='font', value="'Inter', system-ui, sans-serif", category='typography'),
            RenderToken(name='spacing-md', token_type='spacing', value='1rem', category='layout'),
            RenderToken(name='radius-md', token_type='radius', value='0.375rem', category='layout'),
            RenderToken(name='shadow-md', token_type='shadow', value='0 4px 6px -1px rgba(0, 0, 0, 0.1)', category='layout'),
        ]
        css = self.provider._generate_tokens_css(tokens)
        self.assertIn('--color-primary: #3B82F6;', css)
        self.assertIn('--color-secondary: #64748B;', css)
        self.assertIn('--color-accent: #06B6D4;', css)
        self.assertIn('--font-heading:', css)
        self.assertIn('--spacing-md: 1rem;', css)
        self.assertIn('--radius-md: 0.375rem;', css)
    def test_06_font_pairs_consistency(self):
        """Verify all font pairs refer to recognized webfonts."""
        for pair_id, (heading, body) in _FONT_PAIRS.items():
            self.assertIn(heading, _WEBFONT_FAMILIES, f"Font pair {pair_id} heading '{heading}' not in _WEBFONT_FAMILIES")
            self.assertIn(body, _WEBFONT_FAMILIES, f"Font pair {pair_id} body '{body}' not in _WEBFONT_FAMILIES")

    def test_07_scales_contain_css_values(self):
        """Verify density, corner, and depth scales contain expected CSS dimension units."""
        for d_id, scale in _DENSITY_SCALES.items():
            self.assertIn('spacing-md', scale)
            self.assertTrue(scale['spacing-md'].endswith(('rem', 'px')))

        for c_id, scale in _CORNER_SCALES.items():
            self.assertIn('radius-md', scale)
            self.assertTrue(scale['radius-md'].endswith(('px', 'rem')))

        for s_id, scale in _DEPTH_SCALES.items():
            self.assertIn('shadow-md', scale)

    def test_08_tailwind_theme_application(self):
        """Verify _apply_tailwind_theme emits @theme block with CSS variables."""
        tokens = [
            RenderToken(name='primary', token_type='color', value='#3B82F6', category='brand'),
        ]
        base_css = self.provider._generate_tokens_css(tokens)
        tw_css = self.provider._apply_tailwind_theme(base_css)
        self.assertIn('@theme {', tw_css)
        self.assertIn('--color-primary: #3B82F6;', tw_css)


if __name__ == '__main__':
    unittest.main()

