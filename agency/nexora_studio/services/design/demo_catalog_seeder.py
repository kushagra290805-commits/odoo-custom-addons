# -*- coding: utf-8 -*-
"""Phase 49B — Deterministic Demo Catalog Seeder (Platform Policy).

Provides bounded, deterministic demo product profiles for ecommerce
previews. It is invoked during client environment provisioning (after the
'product' module is installed).

Requirements:
- deterministic (no LLM calls)
- strictly limited size (disposable preview)
- isolated to the client environment (never writes to agency DB)
"""
import logging
from odoo.exceptions import ValidationError

_logger = logging.getLogger(__name__)

# Bounded deterministic catalog profiles.
# This data represents a platform-owned validation fixture, mapped by the
# 'business_category' field from the RequirementModel.
CATALOG_PROFILES = {
    'generic': {
        'categories': ['Featured', 'Essentials'],
        'products': [
            {'name': 'Signature Item', 'price': 49.99, 'categ': 'Featured', 'sku': 'GEN-01', 'desc': 'Our signature high-quality product.'},
            {'name': 'Everyday Essential', 'price': 24.99, 'categ': 'Essentials', 'sku': 'GEN-02', 'desc': 'An everyday essential designed for reliability.'},
            {'name': 'Premium Upgrade', 'price': 89.99, 'categ': 'Featured', 'sku': 'GEN-03', 'desc': 'Premium version with enhanced features.'},
            {'name': 'Basic Bundle', 'price': 34.99, 'categ': 'Essentials', 'sku': 'GEN-04', 'desc': 'A convenient bundle of basics.'},
            {'name': 'Limited Edition', 'price': 129.99, 'categ': 'Featured', 'sku': 'GEN-05', 'desc': 'Exclusive limited edition release.'},
            {'name': 'Travel Size', 'price': 14.99, 'categ': 'Essentials', 'sku': 'GEN-06', 'desc': 'Compact and travel-friendly.'},
        ],
    },
    'fashion': {
        'categories': ['Apparel', 'Accessories', 'Footwear'],
        'products': [
            {'name': 'Classic Cotton Tee', 'price': 29.99, 'categ': 'Apparel', 'sku': 'FAS-01', 'desc': '100% organic cotton classic fit t-shirt.'},
            {'name': 'Denim Jacket', 'price': 89.99, 'categ': 'Apparel', 'sku': 'FAS-02', 'desc': 'Vintage wash denim jacket with silver hardware.'},
            {'name': 'Leather Crossbody Bag', 'price': 119.99, 'categ': 'Accessories', 'sku': 'FAS-03', 'desc': 'Minimalist leather bag with adjustable strap.'},
            {'name': 'Canvas Sneakers', 'price': 59.99, 'categ': 'Footwear', 'sku': 'FAS-04', 'desc': 'Comfortable everyday canvas sneakers.'},
            {'name': 'Wool Fedora', 'price': 45.00, 'categ': 'Accessories', 'sku': 'FAS-05', 'desc': 'Classic wool fedora for all seasons.'},
            {'name': 'Chino Pants', 'price': 65.00, 'categ': 'Apparel', 'sku': 'FAS-06', 'desc': 'Tailored slim-fit chino pants.'},
        ],
    },
    'electronics': {
        'categories': ['Audio', 'Wearables', 'Accessories'],
        'products': [
            {'name': 'Wireless Noise-Canceling Headphones', 'price': 299.99, 'categ': 'Audio', 'sku': 'ELE-01', 'desc': 'Over-ear headphones with active noise cancellation.'},
            {'name': 'Smart Fitness Watch', 'price': 199.99, 'categ': 'Wearables', 'sku': 'ELE-02', 'desc': 'Waterproof smartwatch with heart-rate monitoring.'},
            {'name': 'Bluetooth Earbuds', 'price': 129.99, 'categ': 'Audio', 'sku': 'ELE-03', 'desc': 'Compact true wireless earbuds.'},
            {'name': 'Fast Charging Power Bank', 'price': 49.99, 'categ': 'Accessories', 'sku': 'ELE-04', 'desc': '10000mAh portable charger with USB-C.'},
            {'name': 'Braided Charging Cable', 'price': 19.99, 'categ': 'Accessories', 'sku': 'ELE-05', 'desc': 'Durable 2m braided charging cable.'},
            {'name': 'Smart Home Speaker', 'price': 89.99, 'categ': 'Audio', 'sku': 'ELE-06', 'desc': 'Voice-controlled smart speaker.'},
        ],
    },
    'furniture': {
        'categories': ['Seating', 'Tables', 'Decor'],
        'products': [
            {'name': 'Mid-Century Lounge Chair', 'price': 349.99, 'categ': 'Seating', 'sku': 'FUR-01', 'desc': 'Ergonomic lounge chair with walnut legs.'},
            {'name': 'Minimalist Coffee Table', 'price': 199.99, 'categ': 'Tables', 'sku': 'FUR-02', 'desc': 'Round glass coffee table with metal frame.'},
            {'name': 'Velvet Sofa', 'price': 899.99, 'categ': 'Seating', 'sku': 'FUR-03', 'desc': 'Three-seater velvet sofa in deep emerald.'},
            {'name': 'Ceramic Table Lamp', 'price': 85.00, 'categ': 'Decor', 'sku': 'FUR-04', 'desc': 'Textured ceramic lamp with linen shade.'},
            {'name': 'Oak Dining Table', 'price': 599.99, 'categ': 'Tables', 'sku': 'FUR-05', 'desc': 'Solid oak dining table for six.'},
            {'name': 'Woven Throw Blanket', 'price': 45.00, 'categ': 'Decor', 'sku': 'FUR-06', 'desc': 'Cozy cotton woven throw.'},
        ],
    }
}

def seed_catalog(registry, cursor, EnvironmentCls, business_category=None):
    """Seed the bounded deterministic catalog profile into the client DB.

    Operates strictly within the provided isolated client environment cursor.
    Does not commit (relies on the caller's transaction manager).
    Idempotent: skips seeding if products already exist.
    """
    env = EnvironmentCls(cursor, 1, {})

    # Verify the product module is installed.
    if 'product.template' not in env:
        _logger.warning("Catalog seeding skipped: 'product' module not installed.")
        return False

    Product = env['product.product']
    Category = env['product.category']

    # Normalize business category to a known profile.
    normalized = (business_category or '').lower().strip()
    profile_key = 'generic'
    if 'fashion' in normalized or 'apparel' in normalized or 'clothing' in normalized:
        profile_key = 'fashion'
    elif 'electronic' in normalized or 'tech' in normalized:
        profile_key = 'electronics'
    elif 'furniture' in normalized or 'home' in normalized:
        profile_key = 'furniture'

    profile = CATALOG_PROFILES[profile_key]

    # Idempotency check: only skip if demo products from THIS profile are present.
    # We use default_code (SKU) as the canonical identity boundary.
    profile_skus = [p['sku'] for p in profile['products']]
    if Product.search_count([('default_code', 'in', profile_skus)]) > 0:
        _logger.info("Catalog seeding skipped: demo products already exist.")
        return False

    # Create categories
    cat_map = {}
    for cat_name in profile['categories']:
        cat = Category.create({'name': f"[Demo] {cat_name}"})
        cat_map[cat_name] = cat.id

    # Create products
    for p_data in profile['products']:
        Product.create({
            'name': f"[Demo] {p_data['name']}",
            'list_price': p_data['price'],
            'default_code': p_data['sku'],
            'description_sale': p_data['desc'],
            'categ_id': cat_map.get(p_data['categ']),
            'type': 'consu', # Consumable ensures in-stock behavior without complex inventory rules
        })

    _logger.info("Deterministic catalog seeded with profile '%s'.", profile_key)
    return True
