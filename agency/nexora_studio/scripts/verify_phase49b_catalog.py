# -*- coding: utf-8 -*-
"""Phase 49B — E2E Demo Catalog Verification"""
import logging
import sys
import time

sys.path.append(r"D:\ODOO\community\odoo")
import odoo  # noqa: E402
import odoo.tools  # noqa: E402,F401

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
_logger = logging.getLogger("Phase49B-E2E")

def main():
    odoo.tools.config.parse_config(
        ['-c', r'D:\ODOO\configs\dev.conf', '-d', 'nexora_studio']
    )
    from odoo.modules.registry import Registry
    from odoo.api import Environment

    agency_registry = Registry('nexora_studio')

    with agency_registry.cursor() as agency_cr:
        env = Environment(agency_cr, odoo.SUPERUSER_ID, {})
        project = env['nexora.project'].search([], limit=1)
        if not project:
            project = env['nexora.project'].create({'name': 'Phase 49B Test Project'})

        db_name = 'p49b_demo_test'

        # Cleanup
        old = env['nexora.client_environment'].search([('db_name', '=', db_name)])
        if old:
            _logger.info("Cleaning up old env...")
            old.write({'status': 'deleted'})
            old.unlink()
            env.cr.commit()
        if odoo.service.db.exp_db_exist(db_name):
            odoo.service.db.exp_drop(db_name)

        env_record = env['nexora.client_environment'].create({
            'project_id': project.id,
            'name': 'Phase 49B Test Env',
            'db_name': db_name
        })
        env.cr.commit()

        _logger.info("1. Provisioning client DB...")
        env['nexora.client_environment_service']._provision(env_record)
        env.cr.commit()

        _logger.info("2. Provisioning modules (w/ business_category 'fashion')...")
        summary = env['nexora.client_environment_service'].provision_modules(
            env_record.id, ['products'], business_category='fashion'
        )
        env.cr.commit()
        _logger.info("Summary installed: %s", summary.get('installed'))

        _logger.info("3. Retrieving API token...")
        token_res = env['nexora.client_environment_service'].issue_client_api_token(env_record.id)
        token = token_res['token']
        env.cr.commit()

        _logger.info("4. Listing products via client_api_list_products...")
        products_res = env['nexora.client_environment_service'].client_api_list_products(token)
        if not products_res.get('ok'):
            raise AssertionError(f"FAIL: {products_res}")

        products = products_res.get('products', [])
        _logger.info("Found %d products", len(products))

        if len(products) == 0:
            raise AssertionError("No products seeded!")

        for p in products:
            _logger.info("  - %s: %s ($%s)", p['sku'], p['name'], p['price'])
            if "[Demo]" not in str(p['name']):
                raise AssertionError("Product name must contain [Demo]")

        _logger.info("5. Idempotency test: Re-provisioning...")
        summary_2 = env['nexora.client_environment_service'].provision_modules(
            env_record.id, ['products'], business_category='fashion'
        )
        env.cr.commit()
        products_res_2 = env['nexora.client_environment_service'].client_api_list_products(token)
        products_2 = products_res_2.get('products', [])

        if len(products_2) != len(products):
            raise AssertionError(f"Idempotency failed: expected {len(products)}, got {len(products_2)}")

        _logger.info("6. Cleanup...")
        env_record.write({'status': 'deleted'})
        env['nexora.client_environment_service']._delete(env_record)
        env.cr.commit()

        _logger.info("SUCCESS: Phase 49B bounded ecommerce demo catalog seeding verified.")

if __name__ == '__main__':
    main()
