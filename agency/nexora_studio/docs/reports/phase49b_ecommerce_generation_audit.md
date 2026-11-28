# Phase 49B: Production Ecommerce Generation Audit

## 1. Ecommerce Generation Call Graph

The current ecommerce generation path is orchestrated through the canonical `WebsiteGenerationPipeline`, managed by `GenerationCoordinator` and tracked by `BuilderSessionService`. The path is strictly separated into LLM-driven intelligence and deterministic platform policy:

1. **RequirementEngine / Capability Inference**: 
   Analyzes the client brief. `infer_capabilities` (in `capability_policy.py`) detects terms like "ecommerce", "store", or "checkout" and maps them to the `products` and `orders` capabilities.
2. **PlanningEngine**: 
   Bypasses the LLM for routing. It uses a deterministic `DOMAIN_TEMPLATES` mapping for the "Ecommerce" domain to inject canonical routes (`/`, `/products`, `/contact`).
3. **ArchitectureEngine**: 
   Applies deterministic `page_patterns` to select layout sections (e.g., `Hero`, `CatalogGrid`, `ProductDetail`).
4. **Design & Component Engines**: 
   `ComponentIntelligenceEngine` maps abstract components to concrete UI implementations.
5. **ContentEngine**: 
   Generates static marketing copy (e.g., Hero headers, FAQs, About sections).
6. **WorkspaceGeneratorEngine & CodeGenerationEngine**: 
   Scaffolds the Vite frontend. It relies on a pre-defined frontend API contract (`src/lib/clientApi.js`) and Cart state management (`src/lib/cart.js`).

## 2. Responsibility Split (LLM vs Deterministic Data)

The architecture correctly isolates creative generation from transactional data:

- **LLM-Generated**: Brand identity, visual direction, color palettes, static marketing content, typography, and page structure composition.
- **Deterministic (Platform-Owned)**: The Product Catalog, Categories, Cart State, and API boundaries. 

**The 100-Product "Fixture"**: 
An audit of `clientApi.js`, `client_routes.py` (BFF), and `client_environment_service.py` reveals that the "100 products" is a strict deterministic **pagination limit** (`limit = max(1, min(int(limit), 100))`) enforced by the BFF and Frontend API to prevent unbounded queries. It is an API safety threshold, not a hallucinated LLM dataset. The BFF reads exclusively from the client's isolated Odoo DB tenant (`product.product`). Because the LLM does not generate the product data, it cannot hallucinate non-existent products.

## 3. Requirement-to-Generation Propagation & Gaps

- **Requirement Extraction**: The Supervisor (Sol) interprets the brief and passes instructions. However, if a client requests specific product niches (e.g., "A store selling handmade wooden chairs"), the LLM generates the *site copy*, but the *products* in the preview remain empty (or fall back to generic Odoo demo data).
- **Environment Provisioning**: `client_environment_service.py` currently provisions the Odoo DB with `demo=False`. Thus, the generated site preview has zero products unless manually populated.
- **Gap**: There is no mechanism to seed niche-aligned, high-quality **demo products** into the client's Odoo database during the generation pipeline. If the LLM generates the products, it violates the deterministic data constraint. If we don't generate them, the preview is empty.

## 4. Phase 49B Implementation Scope

To reliably generate production-oriented ecommerce websites without introducing new orchestrators, the following scope is defined:

### MUST IMPLEMENT (Phase 49B)
1. **Strict Data Boundary Enforcement**: Ensure the Supervisor (Sol) and Executor (Luna) never generate or inject product data into the codebase or database. The API contract (`clientApi.js`) must remain strictly untouched by the LLM.
2. **Deterministic Catalog Seeding**: Implement a deterministic catalog seeder (a Nexora-owned platform capability, perhaps an extension to `client_environment_service.py`) that populates the Odoo DB with a bounded, structured set of demo products to make the preview functional. This must be explicitly marked as demo data, not a production catalog.
3. **Cart State Isolation**: Maintain the Cart state strictly on the client-side (`src/lib/cart.js`) until the checkout boundary is reached. The BFF (`client_routes.py`) should handle checkout handoff without maintaining server-side cart state.

### SHOULD IMPLEMENT
1. **Niche-Aligned Demo Data**: Allow the `RequirementEngine` to extract a "product category niche" (e.g., "Apparel", "Electronics") from the brief, and pass this single deterministic scalar to the Catalog Seeder to pick from pre-approved, platform-owned demo product datasets.

### DEFER
1. **Complex Inventory Management**: Real-time stock sync, multi-warehouse routing, and BOMs in the generated frontend.
2. **Real Payment Processing**: Generating active Stripe/payment integrations; mock the checkout boundary for now.
