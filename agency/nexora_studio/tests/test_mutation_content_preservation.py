# -*- coding: utf-8 -*-
"""Regression: visual-editor MUTATION re-materialization must preserve the
generated website's brief-derived content.

Defect (confirmed live on session 1209): every element/theme edit runs
``run_generation(mode='MUTATION')`` with a NEW GenerationCoordinator whose
process-local checkpoint store is empty. The coordinator therefore built a
blank WebsiteGenerationArtifact (no requirements, content, assets, design)
and CodeGenerationEngine re-wrote every page with placeholders — the
business name, treatments, reviews and contact copy generated from the brief
disappeared from the live site after the first edit.

Fix: MUTATION runs without a checkpoint hydrate the artifact from the durable
``.nexora/workspace_meta.json`` snapshot written by WorkspaceGeneratorEngine,
then overlay the canonical version (layout / editor_props / theme) as before.
"""
import dataclasses
import json
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock

sys.path.insert(0, r'D:\ODOO\community\odoo')

from odoo.tools import config
import odoo.modules.module as m

config.parse_config(['-c', r'D:\ODOO\configs\dev.conf'])
m.initialize_sys_path()

import odoo  # noqa: E402,F401

from odoo.addons.nexora_studio.services.generation.core.generation_context import (  # noqa: E402
    ArchitectureModel, Assets, ComponentTree, Content, GenerationContext,
    RequirementModel, Theme, WebsiteGenerationArtifact)
from odoo.addons.nexora_studio.services.generation.core.generation_state_manager import (  # noqa: E402
    GenerationStateManager)
from odoo.addons.nexora_studio.services.generation.engines.code_generation_engine import (  # noqa: E402
    CodeGenerationEngine)
from odoo.addons.nexora_studio.services.design.react_component_library import (  # noqa: E402
    ReactComponentLibrary)

BUSINESS = 'Nexora Stellar Dental'
TREATMENT = 'Dental Implants'
REVIEW = 'The gentlest check-up I have ever had.'

HIERARCHY = {
    'page_home': {'type': 'page', 'path': '/',
                  'sections': ['Hero', 'ServicesGrid', 'Testimonial', 'ContactCTA']},
    'page_services': {'type': 'page', 'path': '/services',
                      'sections': ['Hero', 'ServicesGrid', 'Testimonial']},
}


class _ScaffoldWorkspace:
    def __init__(self):
        self.files = dict(ReactComponentLibrary().synthesize_all())

    def write_file(self, path, content):
        self.files[path] = content

    def write_binary(self, path, data):
        self.files[path] = b'<binary>'

    def read_file(self, path):
        return self.files.get(path, '')

    def exists(self, path):
        return path in self.files


def _generated_artifact():
    """Artifact as it stands after a FULL generation for the dental brief."""
    return WebsiteGenerationArtifact(
        requirements=RequirementModel(
            raw_input='Business: %s - Healthcare & Dental Specialists' % BUSINESS,
            domain='Healthcare', business_name=BUSINESS,
            business_category='Healthcare & Dental Specialists',
            goals=['Home', 'Treatments', 'Dentists', 'Pricing', 'Contact'],
            features=['Online Appointment Booking', 'Patient Reviews', 'Mobile Responsive'],
            mobile_expected=True,
            branding={'business_name': BUSINESS, 'services': ['General Dentistry', TREATMENT]}),
        architecture=ArchitectureModel(layout_strategy='standard_document',
                                       component_hierarchy=dict(HIERARCHY)),
        component_tree=ComponentTree(nodes=[], dependencies=['react']),
        theme=Theme(colors={'background': '#f7faf7', 'foreground': '#1f2a24',
                            'primary': '#2f6b4f', 'primary_foreground': '#ffffff',
                            'secondary': '#475569', 'accent': '#0e7490',
                            'border': '#e2e8f0', 'muted': '#5f6b7a', 'card': '#ffffff'},
                    font_heading='Lora', font_body='Inter'),
        content=Content(pages={
            '/': {'seo': {'title': BUSINESS, 'description': 'Modern dental care'},
                  'sections': [
                      {'type': 'Hero', 'semantic_heading': 'Exceptional Dental Care for Every Smile',
                       'body': 'Welcome to %s.' % BUSINESS, 'items': []},
                      {'type': 'ServicesGrid', 'semantic_heading': 'Our Treatments',
                       'body': 'Comprehensive dental care.',
                       'items': [{'title': 'General Dentistry', 'body': 'Check-ups and cleanings.'},
                                 {'title': TREATMENT, 'body': 'Long-lasting tooth replacement.'}]},
                      {'type': 'Testimonial', 'semantic_heading': 'Loved by Our Patients',
                       'body': REVIEW, 'items': []},
                      {'type': 'ContactCTA', 'semantic_heading': 'Book Your Visit Today',
                       'body': 'Book online in minutes.', 'items': []},
                  ]},
        }),
        assets=Assets(images=[], icons=[], fonts=[]),
        generation_metadata={'page_pattern': {
            'id': 'professional_service',
            'home_sections': HIERARCHY['page_home']['sections'],
            'secondary_sections': ['Hero', 'Content']}},
    )


def _snapshot_of(artifact):
    """Mirror WorkspaceGeneratorEngine's durable payload (JSON round-trip)."""
    payload = {
        'schema_version': '1.0',
        'requirements': dataclasses.asdict(artifact.requirements),
        'blueprint': {'layout': {'hierarchy': ['/', '/services']}},
        'architecture': dataclasses.asdict(artifact.architecture),
        'theme': dataclasses.asdict(artifact.theme),
        'template': dataclasses.asdict(artifact.template),
        'design': artifact.design,
        'component_tree': dataclasses.asdict(artifact.component_tree),
        'assets': dataclasses.asdict(artifact.assets),
        'content': dataclasses.asdict(artifact.content),
        'generation_metadata': {k: artifact.generation_metadata[k]
                                for k in ('page_pattern', 'visual_direction')
                                if k in artifact.generation_metadata},
    }
    return json.loads(json.dumps(payload, default=str))


def _mutation_start_artifact():
    """What the coordinator builds for a MUTATION run with no checkpoint:
    a blank artifact + the canonical version's layout overlay."""
    blank = WebsiteGenerationArtifact()
    return blank.evolve(
        requirements=dataclasses.replace(blank.requirements, raw_input='Business: %s' % BUSINESS),
        architecture=dataclasses.replace(blank.architecture, component_hierarchy=dict(HIERARCHY)))


def _render(artifact):
    engine = CodeGenerationEngine(MagicMock())
    workspace = _ScaffoldWorkspace()

    def gen(op, payload):
        import re
        mm = re.search(r'named (\w+)', payload.get('task', ''))
        name = mm.group(1) if mm else 'X'
        return {'full_content': 'function %s() { return (<section aria-label="hero">'
                                '<h1>{"Exceptional Dental Care"}</h1></section>) }' % name}

    runtime = SimpleNamespace(ai=SimpleNamespace(generate=gen), workspace=workspace)
    result = engine.execute(artifact, runtime)
    pages = {p: c for p, c in workspace.files.items()
             if p.startswith('src/pages/') and isinstance(c, str)}
    return result, pages, workspace.files


def _all_text(pages):
    return '\n'.join(pages.values())


class TestSnapshotHydration(unittest.TestCase):

    def test_01_blank_mutation_artifact_loses_brief_content(self):
        """Documents the defect: the pre-fix MUTATION input renders none of
        the brief-derived copy."""
        _, pages, _ = _render(_mutation_start_artifact())
        text = _all_text(pages)
        self.assertNotIn(TREATMENT, text)
        self.assertNotIn(REVIEW, text)

    def test_02_hydrated_mutation_preserves_generated_pages(self):
        original = _generated_artifact()
        _, original_pages, _ = _render(original)
        self.assertIn(TREATMENT, _all_text(original_pages))
        self.assertIn(REVIEW, _all_text(original_pages))

        hydrated = GenerationStateManager.hydrate_artifact_from_snapshot(
            _mutation_start_artifact(), _snapshot_of(original))
        result, hydrated_pages, _ = _render(hydrated)
        self.assertTrue(result.success, result.error)
        self.assertEqual(set(hydrated_pages), set(original_pages))
        for path, src in original_pages.items():
            self.assertEqual(hydrated_pages[path], src,
                             'MUTATION re-materialization changed %s' % path)

    def test_03_requirements_traceable_after_hydration(self):
        hydrated = GenerationStateManager.hydrate_artifact_from_snapshot(
            _mutation_start_artifact(), _snapshot_of(_generated_artifact()))
        req = hydrated.requirements
        self.assertEqual(req.business_name, BUSINESS)
        self.assertEqual(req.goals, ['Home', 'Treatments', 'Dentists', 'Pricing', 'Contact'])
        self.assertIn('Patient Reviews', req.features)
        self.assertTrue(req.mobile_expected)
        self.assertEqual(hydrated.generation_metadata['page_pattern']['id'], 'professional_service')
        self.assertIn('modular_blueprint', hydrated.generation_metadata)

    def test_04_non_generation_snapshot_is_ignored(self):
        start = _mutation_start_artifact()
        for snap in ({'initialized': True, 'session_id': 1}, None, [], 'x'):
            self.assertIs(GenerationStateManager.hydrate_artifact_from_snapshot(start, snap), start)

    def test_05_unknown_and_malformed_sections_are_tolerated(self):
        start = _mutation_start_artifact()
        snap = _snapshot_of(_generated_artifact())
        snap['requirements']['future_field'] = 'ignored'
        snap['theme'] = 'not-a-dict'
        snap['content']['pages'] = snap['content']['pages']
        hydrated = GenerationStateManager.hydrate_artifact_from_snapshot(start, snap)
        self.assertEqual(hydrated.requirements.business_name, BUSINESS)
        self.assertEqual(hydrated.theme, start.theme)  # malformed -> current kept
        self.assertIn('/', hydrated.content.pages)

    def test_06_existing_generation_metadata_wins(self):
        start = _mutation_start_artifact().evolve(
            generation_metadata={'page_pattern': {'id': 'live'}})
        hydrated = GenerationStateManager.hydrate_artifact_from_snapshot(
            start, _snapshot_of(_generated_artifact()))
        self.assertEqual(hydrated.generation_metadata['page_pattern'], {'id': 'live'})


class TestCoordinatorSnapshotLoad(unittest.TestCase):

    def _coordinator(self):
        from odoo.addons.nexora_studio.services.generation.core.generation_coordinator import (
            GenerationCoordinator)
        coord = GenerationCoordinator.__new__(GenerationCoordinator)
        coord.state_manager = GenerationStateManager()
        return coord

    def _session(self, path):
        return SimpleNamespace(workspace_id=SimpleNamespace(workspace_path=path))

    def _context(self):
        return GenerationContext(context_id='ctx', artifact=_mutation_start_artifact())

    def test_07_loads_session_workspace_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, '.nexora'))
            with open(os.path.join(tmp, '.nexora', 'workspace_meta.json'), 'w', encoding='utf-8') as fh:
                json.dump(_snapshot_of(_generated_artifact()), fh)
            ctx = self._coordinator()._hydrate_from_workspace_snapshot(self._context(), self._session(tmp))
        self.assertEqual(ctx.artifact.requirements.business_name, BUSINESS)
        self.assertIn('/', ctx.artifact.content.pages)

    def test_08_missing_or_corrupt_snapshot_is_non_fatal(self):
        coord = self._coordinator()
        base = self._context()
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIs(coord._hydrate_from_workspace_snapshot(base, self._session(tmp)), base)
            os.makedirs(os.path.join(tmp, '.nexora'))
            with open(os.path.join(tmp, '.nexora', 'workspace_meta.json'), 'w', encoding='utf-8') as fh:
                fh.write('{not json')
            self.assertIs(coord._hydrate_from_workspace_snapshot(base, self._session(tmp)), base)
        self.assertIs(coord._hydrate_from_workspace_snapshot(base, self._session(None)), base)


if __name__ == '__main__':
    unittest.main()
