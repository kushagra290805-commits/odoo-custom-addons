# F02 fresh generation — isolated offline receipt

Marker: **NEXORA-COORD-20261114-F02-FRESH-GENERATION-OFFLINE-01 / PASS**

Technical execution gate: **PAUSED_PENDING_RECONCILIATION**. F01 excluded. This is synthetic offline evidence, not live runtime or native acceptance.

The harness reuses the guards and AST definition loader recovered from accepted resumed-context receipt `exec-a6d4f657-d1b7-4951-b2ef-7822665ddc42`. It extracts `synthetic_artifact` and `MemoryWorkspace` from `test_artifact_optimization_order.py`; that module's imports/bootstrap are never executed. No product source was edited.

## Exact retained run

Working directory: `D:\ODOO`

```powershell
$receiptPath='custom-addons/agency/nexora_studio/tests/f02_fresh_generation_isolated.result.json'
python -I -S -B custom-addons/agency/nexora_studio/tests/f02_fresh_generation_isolated.py | Set-Content -LiteralPath $receiptPath -Encoding utf8
if ($LASTEXITCODE -ne 0) { throw "F02 isolated harness failed: $LASTEXITCODE" }
```

Retained run tool receipt: `61d09e`, exit 0. The shell retains stdout outside the guarded target process; target execution itself makes no filesystem writes. This rerun retained full JSON after the successful preceding run (`48d0d7`) was truncated by the display limit. An initial harness assertion failed (`86290a`) because its fake progress storage did not save the current checkpoint and incorrectly expected cleared metadata keys to be absent instead of empty dictionaries. Only the harness fake/assertion was corrected; target source and target acceptance logic were unchanged.

SHA-256:

- Harness `f02_fresh_generation_isolated.py`: `74e8117d1931d29f578842530c715128b47d8952f9fdb076b50214713bbf361e`
- Full result `f02_fresh_generation_isolated.result.json`: `7dc52a2ebdb3b0a9f6dbce5a084b7be8e4d2800ce106aeb7877a54fe1b942090`

## Results and assertions

Each case calls the actual `GenerationCoordinator.start_generation` once with a synthetic PENDING checkpoint in FULL mode. The actual pipeline constructor, registry and run loop execute. Optimization, renderer coordination/provider contract checks, workspace materialization coordination, code generation, review coordination, full/build validation coordination, preview coordination, browser identity/final acceptance checks, and Supervisor projection/acceptance remain actual source definitions. Explicit import redirects are the only AST changes to those definitions.

- Matching: COMPLETED, Supervisor accepted; 20 transitions ending at DEPLOYMENT_READY; one synthetic browser call and one Supervisor EVALUATE call; identity verified and final acceptance true.
- Mismatched: after preview, the synthetic rendered-files observation returns 64 zeroes instead of the in-memory file manifest hash. Both actual browser-validation attempts reject identity and final acceptance. The pipeline exhausts its existing retry budget and the coordinator raises `Engine execution failed: Final acceptance failed`. No GenerationCompleted event, accepted Supervisor review, accepted checkpoint, or verified browser-evidence promotion occurs. EVALUATE calls observed: 0; zero calls are not required by the assertion.
- Original artifact identity: `a80a3a290143e9a33e7f77a15245c42001bb1a9b9e5c9e1200acea690392f585`.
- Optimized artifact identity: `a55a1da785cb333f39e57f25060eecec70994c8983fa34476d0564165b28dae1`.
- Optimization deduplicates images/icons, removes unused dependency and empty metadata. The optimized identity is asserted across downstream stage inputs, renderer I/O, build I/O, synthetic browser observation and matching Supervisor evidence. The in-memory snapshot's content/assets/component tree equal the optimized artifact, and generated page code contains the fixture's canonical copy.
- Caller-owned artifact/context remain unchanged. Post-run mutations of five optimized nested descendants additionally verify independent nested data.
- Actual capability audit and Supervisor projection retain `leads.fulfilled = None` (JSON null), without authoritative capability producer evidence.

Exact assertions are in the retained harness. The full result contains each exercised source file/symbol/line, transitions, observed identities, materialized in-memory filenames, mock boundaries, and all 23 before/after SHA-256 source fingerprints. Every source fingerprint matches.

## Isolation and boundaries

Guards are installed before loading application definitions: isolated/no-site/no-bytecode Python; allowlisted source reads; forbidden writes, network, subprocess, database/native-library access, environment access and thread starts; preloaded-standard-library/explicit-offline import allowlist. No Odoo import, configuration parsing, package initialization, application bootstrap or real runtime I/O occurred. Guard violations: zero.

Explicit fakes: twelve pre-F02 stages, runtime handles/hooks, checkpoint/progress storage, ORM records/events, rendering provider response, workspace adapter and rendered-files observation, review-tool responses, dependency install/build responses, preview-service responses, Playwright observations, Supervisor inference responses. The unused photo-download boundary is forbidden. No target acceptance or optimization method is replaced.

Earlier resumed-context evidence and accepted F10/F12/F15 work were not edited or rerun. Only this harness, its JSON result and this receipt were created.
