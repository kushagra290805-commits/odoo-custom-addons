# -*- coding: utf-8 -*-
from odoo import models, api
import logging

_logger = logging.getLogger(__name__)

class CapabilityProvidersService(models.AbstractModel):
    _name = 'nexora.capability_providers_service'
    _description = 'Canonical Capability Providers Service'

    @api.model
    def register_all_providers(self, namespace=None):
        """
        Dynamically installs/registers all native production capability providers.
        """
        _logger.info("Registering all native capability providers into UCEL...")
        providers = self._get_native_providers()
        registry = self.env['nexora.capability_registry'].sudo()
        installer = self.env['nexora.plugin_installer_service']
        
        for p in providers:
            code = p['capability_id']
            if namespace and namespace != code:
                continue
            # A placeholder cannot supply review evidence. Missing models and
            # already registered (including disabled) providers stay unchanged.
            if p['implementation_model'] == 'nexora.provider.placeholder' or p['implementation_model'] not in self.env:
                continue
            existing = registry.search([('capability_code', 'in', [code, p['capability_code']])], limit=1)
            if not existing:
                try:
                    # Package/binary requirements are not plugin graph edges.
                    # Probe locally before registration; never install here.
                    import importlib.util, shutil, json
                    runtime_requirements = [d for d in p.get('dependencies',[]) if ':' in d]
                    available = True
                    for requirement in runtime_requirements:
                        kind, name = requirement.split(':',1)
                        if kind == 'python':
                            available = available and importlib.util.find_spec(name) is not None
                        elif kind == 'binary':
                            available = available and shutil.which(name) is not None
                        else:
                            available = False
                    if not available:
                        _logger.info('Native runtime requirements unavailable for %s; registration skipped',code)
                        continue
                    _logger.info(f"Installing {p['capability_code']}...")
                    # capability_id is derived by the immutable descriptor.
                    from ..models.plugin_descriptor import PluginDescriptor
                    desc = PluginDescriptor(
                        capability_code=code,
                        display_name=p['display_name'],
                        category='tool',
                        version=p.get('version', '1.0.0'),
                        author='Nexora Studio',
                        provider=p['provider'],
                        implementation_model=p['implementation_model'],
                        checksum='native',
                        supported_platforms=['linux', 'windows', 'darwin'],
                        supports_local=True,
                        supports_remote=False,
                        supports_async=True,
                        permissions=['network', 'filesystem'] if p.get('requires_filesystem') else ['network'],
                        dependencies=[d for d in p.get('dependencies',[]) if ':' not in d],
                        optional_dependencies=[],
                        minimum_runtime_version='1.0',
                        maximum_runtime_version='2.0',
                        metadata_version='1.0'
                    )
                    installed = installer.install_descriptor(desc)
                    installed.write({'metadata_json':json.dumps({'runtime_requirements':runtime_requirements,
                                                                 'registration_source':'native_provider'})})
                except Exception as e:
                    _logger.error(f"Failed to register provider {p['capability_code']}: {e}")
        return True

    def _get_native_providers(self):
        return [
            {
                'capability_id': 'mcp.search',
                'capability_code': 'search',
                'display_name': 'Google Search',
                'category': 'Business Intelligence',
                'provider': 'google',
                'implementation_model': 'nexora.provider.google_search',
                'dependencies': ['python:google-api-python-client']
            },
            {
                'capability_id': 'mcp.github',
                'capability_code': 'github',
                'display_name': 'GitHub API',
                'category': 'Developer Tools',
                'provider': 'github',
                'implementation_model': 'nexora.provider.github',
                'dependencies': ['python:PyGithub']
            },
            {
                'capability_id': 'mcp.playwright',
                'capability_code': 'playwright',
                'display_name': 'Playwright Browser Automation',
                'category': 'Browser Automation',
                'provider': 'microsoft',
                'implementation_model': 'nexora.provider.playwright',
                'dependencies': ['python:playwright']
            },
            {
                'capability_id': 'mcp.figma',
                'capability_code': 'figma',
                'display_name': 'Figma Design Import',
                'category': 'Design',
                'provider': 'figma',
                'implementation_model': 'nexora.provider.figma',
                'dependencies': ['python:requests']
            },
            {
                'capability_id': 'npm',
                'capability_code': 'npm',
                'display_name': 'NPM Package Manager',
                'category': 'Developer Tools',
                'provider': 'npmjs',
                'implementation_model': 'nexora.provider.npm',
                'dependencies': ['binary:node']
            },
            {
                'capability_id': 'mcp.eslint',
                'capability_code': 'eslint',
                'display_name': 'ESLint Validator',
                'category': 'Validation',
                'provider': 'eslint',
                'implementation_model': 'nexora.provider.eslint',
                'dependencies': ['npm:eslint']
            },
            {
                'capability_id': 'mcp.page_reviewer',
                'capability_code': 'page_reviewer',
                'display_name': 'Page Reviewer (Placeholder)',
                'category': 'Validation',
                'provider': 'nexora',
                'implementation_model': 'nexora.provider.placeholder'
            },
            {
                'capability_id': 'mcp.section_reviewer',
                'capability_code': 'section_reviewer',
                'display_name': 'Section Reviewer (Placeholder)',
                'category': 'Validation',
                'provider': 'nexora',
                'implementation_model': 'nexora.provider.placeholder'
            },
            {
                'capability_id': 'mcp.crosspage_reviewer',
                'capability_code': 'crosspage_reviewer',
                'display_name': 'Crosspage Reviewer (Placeholder)',
                'category': 'Validation',
                'provider': 'nexora',
                'implementation_model': 'nexora.provider.placeholder'
            },
            {
                'capability_id': 'mcp.business_goal_reviewer',
                'capability_code': 'business_goal_reviewer',
                'display_name': 'Business Goal Reviewer (Placeholder)',
                'category': 'Validation',
                'provider': 'nexora',
                'implementation_model': 'nexora.provider.placeholder'
            },
            {
                'capability_id': 'mcp.brand_reviewer',
                'capability_code': 'brand_reviewer',
                'display_name': 'Brand Reviewer (Placeholder)',
                'category': 'Validation',
                'provider': 'nexora',
                'implementation_model': 'nexora.provider.placeholder'
            },
            {
                'capability_id': 'mcp.design_reviewer',
                'capability_code': 'design_reviewer',
                'display_name': 'Design Reviewer (Placeholder)',
                'category': 'Validation',
                'provider': 'nexora',
                'implementation_model': 'nexora.provider.placeholder'
            }
        ]
