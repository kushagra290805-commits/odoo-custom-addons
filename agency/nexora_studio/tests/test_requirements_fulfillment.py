# -*- coding: utf-8 -*-
"""Regression & Acceptance Suite for Requirements Fulfillment.

Verifies:
  1. PlanningEngine maps requested brief goals ('Home', 'Treatments', 'Dentists', 'Pricing', 'Contact')
     to canonical routes (['/', '/services', '/doctors', '/pricing', '/contact']).
  2. ArchitectureEngine assigns appropriate section compositions to all 5 routes,
     including injecting ContactForm when booking/lead capabilities are present.
  3. ContentEngine guarantees complete, rich structured content (with pricing items, FAQ items,
     and patient reviews) for all architecture routes, even if LLM response is partial or empty.
  4. CodeGenerationEngine generates code for all 5 pages, never outputs blank '<Hero title="Hero" />',
     and binds ContactForm with onSubmitLead.
  5. ValidationEngine audits and confirms requirements fulfillment.
"""
import os
import sys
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
from odoo.addons.nexora_studio.services.generation.engines.planning_engine import PlanningEngine  # noqa: E402
from odoo.addons.nexora_studio.services.generation.engines.architecture_engine import ArchitectureEngine  # noqa: E402
from odoo.addons.nexora_studio.services.generation.engines.content_engine import ContentEngine  # noqa: E402
from odoo.addons.nexora_studio.services.generation.engines.code_generation_engine import CodeGenerationEngine  # noqa: E402
from odoo.addons.nexora_studio.services.generation.engines.validation_engine import ValidationEngine  # noqa: E402
from odoo.addons.nexora_studio.services.design.react_component_library import ReactComponentLibrary  # noqa: E402


class _MockWorkspace:
    def __init__(self):
        self.files = dict(ReactComponentLibrary().synthesize_all())

    def exists(self, path):
        return path in self.files

    def read_file(self, path):
        return self.files.get(path, '')

    def write_file(self, path, content):
        self.files[path] = content


class TestRequirementsFulfillment(unittest.TestCase):

    def setUp(self):
        self.goals = ['Home', 'Treatments', 'Dentists', 'Pricing', 'Contact']
        self.features = ['Online Appointment Booking', 'Patient Reviews', 'Mobile Responsive']
        self.capabilities = ['bookings', 'leads', 'reviews']
        self.requirements = RequirementModel(
            domain='Healthcare',
            business_name='Nexora Stellar Dental',
            business_category='Healthcare & Dental Specialists',
            target_audience='Families and individuals seeking modern dental care',
            goals=self.goals,
            capabilities=self.capabilities,
            branding={
                'business_name': 'Nexora Stellar Dental',
                'business_category': 'Healthcare & Dental Specialists',
                'services': ['Cleanings', 'Implants', 'Orthodontics', 'Teeth Whitening'],
            }
        )
        self.artifact = WebsiteGenerationArtifact(
            requirements=self.requirements,
            generation_metadata={}
        )

    def test_01_planning_engine_resolves_all_5_requested_pages(self):
        routes = PlanningEngine._resolve_page_hierarchy('Healthcare', self.goals)
        self.assertEqual(routes, ['/', '/services', '/doctors', '/pricing', '/contact'])
        self.assertEqual(len(routes), 5)

    def test_02_architecture_engine_injects_contact_form_for_booking(self):
        engine = ArchitectureEngine(MagicMock())
        # Simulate planning metadata
        art = self.artifact.evolve(generation_metadata={
            'modular_blueprint': {
                'layout': {'hierarchy': ['/', '/services', '/doctors', '/pricing', '/contact']},
                'component': {'abstract_components': []}
            },
            'page_pattern': {
                'id': 'professional_service',
                'home_sections': ['Hero', 'ServicesGrid', 'Testimonial', 'ContactCTA'],
                'secondary_sections': ['Hero', 'Content'],
                'secondary_pages': {
                    'services': ['Hero', 'ServicesGrid', 'Testimonial'],
                    'doctors': ['Hero', 'Content', 'Testimonial'],
                    'pricing': ['Hero', 'Pricing', 'FAQ'],
                    'contact': ['Hero', 'Content'],
                }
            }
        })
        runtime = SimpleNamespace(ai=MagicMock())
        res = engine.execute(art, runtime)
        self.assertTrue(res.success)
        hierarchy = res.artifact.architecture.component_hierarchy
        paths = [comp['path'] for comp in hierarchy.values() if comp.get('type') == 'page']
        self.assertEqual(paths, ['/', '/services', '/doctors', '/pricing', '/contact'])
        
        # Check contact page includes ContactForm
        contact_page = next(comp for comp in hierarchy.values() if comp.get('path') == '/contact')
        self.assertIn('ContactForm', contact_page['sections'])

    def test_03_content_engine_guarantees_structured_items_and_copy(self):
        # Create artifact with architecture for 5 pages
        hierarchy = {
            'page_home': {'type': 'page', 'path': '/', 'sections': ['Hero', 'ServicesGrid', 'Testimonial', 'ContactCTA']},
            'page_services': {'type': 'page', 'path': '/services', 'sections': ['Hero', 'ServicesGrid', 'Testimonial']},
            'page_doctors': {'type': 'page', 'path': '/doctors', 'sections': ['Hero', 'Content', 'Testimonial']},
            'page_pricing': {'type': 'page', 'path': '/pricing', 'sections': ['Hero', 'Pricing', 'FAQ']},
            'page_contact': {'type': 'page', 'path': '/contact', 'sections': ['Hero', 'Content', 'ContactForm']},
        }
        art = self.artifact.evolve(architecture=ArchitectureModel(
            component_hierarchy=hierarchy
        ))
        engine = ContentEngine(MagicMock())
        # Simulate LLM returning empty response
        runtime = SimpleNamespace(ai=SimpleNamespace(generate=lambda *a, **k: {'response': '{}'}))
        res = engine.execute(art, runtime)
        self.assertTrue(res.success)
        pages = res.artifact.content.pages
        self.assertEqual(len(pages), 5)
        for p in ('/', '/services', '/doctors', '/pricing', '/contact'):
            self.assertIn(p, pages)
            self.assertTrue(pages[p]['seo']['title'])
            self.assertTrue(pages[p]['seo']['description'])
        
        # Verify Pricing page has structured items
        pricing_sec = next(s for s in pages['/pricing']['sections'] if s['type'] == 'Pricing')
        self.assertGreaterEqual(len(pricing_sec['items']), 3)
        self.assertEqual(pricing_sec['items'][0]['price'], '$89')

        # Verify FAQ has Q&As
        faq_sec = next(s for s in pages['/pricing']['sections'] if s['type'] == 'FAQ')
        self.assertGreaterEqual(len(faq_sec['items']), 3)

        # Verify Testimonials exist
        test_sec = next(s for s in pages['/doctors']['sections'] if s['type'] == 'Testimonial')
        self.assertGreaterEqual(len(test_sec['items']), 2)

    def test_04_code_generation_engine_emits_5_pages_and_never_blank_hero(self):
        hierarchy = {
            'page_home': {'type': 'page', 'path': '/', 'sections': ['Hero', 'ServicesGrid', 'Testimonial', 'ContactCTA']},
            'page_services': {'type': 'page', 'path': '/services', 'sections': ['Hero', 'ServicesGrid', 'Testimonial']},
            'page_doctors': {'type': 'page', 'path': '/doctors', 'sections': ['Hero', 'Content', 'Testimonial']},
            'page_pricing': {'type': 'page', 'path': '/pricing', 'sections': ['Hero', 'Pricing', 'FAQ']},
            'page_contact': {'type': 'page', 'path': '/contact', 'sections': ['Hero', 'Content', 'ContactForm']},
        }
        art = self.artifact.evolve(
            architecture=ArchitectureModel(component_hierarchy=hierarchy),
            theme=Theme(design_tokens={}, colors={}),
            assets=Assets(),
            component_tree=ComponentTree()
        )
        content_engine = ContentEngine(MagicMock())
        runtime_ai = SimpleNamespace(ai=SimpleNamespace(generate=lambda *a, **k: {'response': '{}'}))
        c_res = content_engine.execute(art, runtime_ai)
        art = c_res.artifact

        workspace = _MockWorkspace()
        runtime_codegen = SimpleNamespace(
            workspace=workspace,
            ai=SimpleNamespace(generate=lambda *a, **k: {'code': ''})
        )
        codegen = CodeGenerationEngine(MagicMock())
        res = codegen.execute(art, runtime_codegen)
        self.assertTrue(res.success, res.error)

        # Check pages were generated
        self.assertTrue(workspace.exists('src/pages/index.tsx'))
        self.assertTrue(workspace.exists('src/pages/services.tsx'))
        self.assertTrue(workspace.exists('src/pages/doctors.tsx'))
        self.assertTrue(workspace.exists('src/pages/pricing.tsx'))
        self.assertTrue(workspace.exists('src/pages/contact.tsx'))

        # Check SiteLayout has nav items matching goals
        layout_code = workspace.read_file('src/components/SiteLayout.jsx')
        self.assertIn("href: '/services', label: 'Treatments'", layout_code)
        self.assertIn("href: '/doctors', label: 'Dentists'", layout_code)
        self.assertIn("href: '/pricing', label: 'Pricing'", layout_code)
        self.assertIn("href: '/contact', label: 'Contact'", layout_code)

        # Check home page does not have generic <Hero title={'Hero'} /> and uses brief-aware CTA
        home_code = workspace.read_file('src/pages/index.tsx')
        self.assertNotIn('title="Hero"', home_code)
        self.assertNotIn("title={'Hero'}", home_code)
        self.assertIn("label: 'Book an Appointment'", home_code)

        # Check secondary pages do not have blank <Hero title="Hero" /> or <Hero title={'Home'} />
        expected_secondary_titles = {
            'src/pages/services.tsx': "title={'Treatments'}",
            'src/pages/doctors.tsx': "title={'Dentists'}",
            'src/pages/pricing.tsx': "title={'Pricing'}",
            'src/pages/contact.tsx': "title={'Contact Our Clinic'}",
        }
        for page_file, expected_title in expected_secondary_titles.items():
            code = workspace.read_file(page_file)
            self.assertNotIn('title="Hero"', code)
            self.assertNotIn("title={'Hero'}", code)
            self.assertNotIn("title={'Home'}", code)
            self.assertIn(expected_title, code)

        # Check pricing page has PricingCard
        pricing_code = workspace.read_file('src/pages/pricing.tsx')
        self.assertIn('PricingCard', pricing_code)
        self.assertIn('Initial Consultation', pricing_code)
        self.assertIn('$89', pricing_code)

        # Check contact page has ContactForm with clientApi
        contact_code = workspace.read_file('src/pages/contact.tsx')
        self.assertIn('ContactForm', contact_code)
        self.assertIn('onSubmitLead', contact_code)
        self.assertIn('clientApi.createLead', contact_code)

    def test_05_validation_engine_audits_fulfillment(self):
        hierarchy = {
            'page_home': {'type': 'page', 'path': '/', 'sections': ['Hero', 'ServicesGrid', 'Testimonial', 'ContactCTA']},
            'page_services': {'type': 'page', 'path': '/services', 'sections': ['Hero', 'ServicesGrid', 'Testimonial']},
            'page_doctors': {'type': 'page', 'path': '/doctors', 'sections': ['Hero', 'Content', 'Testimonial']},
            'page_pricing': {'type': 'page', 'path': '/pricing', 'sections': ['Hero', 'Pricing', 'FAQ']},
            'page_contact': {'type': 'page', 'path': '/contact', 'sections': ['Hero', 'Content', 'ContactForm']},
        }
        art = self.artifact.evolve(
            architecture=ArchitectureModel(component_hierarchy=hierarchy),
            content=Content(pages={
                p: {'seo': {'title': f'{p} page', 'description': 'desc'}, 'sections': []}
                for p in ('/', '/services', '/doctors', '/pricing', '/contact')
            })
        )
        validator = ValidationEngine(MagicMock())
        issues = []
        audit = validator._audit_requirements_fulfillment(art, issues)
        self.assertEqual(audit['requested_pages_count'], 5)
        self.assertEqual(audit['actual_pages_count'], 5)
        self.assertTrue(audit['all_pages_fulfilled'])
        self.assertEqual(len(issues), 0)

    def test_06_llm_echo_hero_heading_replaced_on_home_and_secondary_pages(self):
        hierarchy = {
            'page_home': {'type': 'page', 'path': '/', 'sections': ['Hero', 'ServicesGrid']},
            'page_services': {'type': 'page', 'path': '/services', 'sections': ['Hero', 'ServicesGrid']},
        }
        # Simulate LLM returning literal "Hero" as semantic_heading on both home and secondary pages
        art = self.artifact.evolve(
            architecture=ArchitectureModel(component_hierarchy=hierarchy),
            content=Content(pages={
                '/': {
                    'seo': {'title': 'Nexora Stellar Dental', 'description': 'Dental care'},
                    'sections': [
                        {'type': 'Hero', 'semantic_heading': 'Hero', 'body': 'Welcome to our clinic.'},
                        {'type': 'ServicesGrid', 'semantic_heading': 'Featured Treatments', 'body': 'Care'},
                    ],
                },
                '/services': {
                    'seo': {'title': 'Treatments | Nexora Stellar Dental', 'description': 'Treatments'},
                    'sections': [
                        {'type': 'Hero', 'semantic_heading': 'Hero', 'body': 'Comprehensive treatments.'},
                        {'type': 'ServicesGrid', 'semantic_heading': 'Our Treatments', 'body': 'Care'},
                    ],
                },
            }),
            theme=Theme(design_tokens={}, colors={}),
            assets=Assets(),
            component_tree=ComponentTree()
        )
        workspace = _MockWorkspace()
        runtime_codegen = SimpleNamespace(
            workspace=workspace,
            ai=SimpleNamespace(generate=lambda *a, **k: {'code': ''})
        )
        codegen = CodeGenerationEngine(MagicMock())
        res = codegen.execute(art, runtime_codegen)
        self.assertTrue(res.success, res.error)

        home_code = workspace.read_file('src/pages/index.tsx')
        self.assertNotIn("title={'Hero'}", home_code)
        self.assertIn("title={'Nexora Stellar Dental'}", home_code)
        self.assertIn("label: 'Book an Appointment'", home_code)

        services_code = workspace.read_file('src/pages/services.tsx')
        self.assertNotIn("title={'Hero'}", services_code)
        self.assertNotIn("title={'Home'}", services_code)
        self.assertIn("title={'Treatments'}", services_code)


if __name__ == '__main__':
    unittest.main()
