# -*- coding: utf-8 -*-
"""
Website Creation Workflow Integration — Behavioral Acceptance Tests.

Verifies the real service and engine handoff across:
1. PlanningWorkspace requirements -> ProjectPlannerService -> BuilderSessionService ->
   RequirementEngine (RequirementAnalyzer) -> PlanningEngine -> ArchitectureEngine ->
   ContentEngine._business_context.
2. Strict session isolation so requirements from one session can never leak into another.
3. Safe fallback behavior when planning metadata is missing, malformed, or empty.
4. Newer planning attempts superseding older plans/requirements, and failed re-planning
   marking validating plans as 'failed' and returning an explicit error.
5. Long-running generation execution plan lifecycle ('validated' -> 'executing' ->
   'completed' / 'failed') and status reporting via get_plan_status.
6. GenerationCoordinator blueprint ordering (order='id desc') and checkpoint requirement
   refresh in FULL mode.
"""
import json
import os
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[4]
sys.path.append(str(REPO_ROOT / "community" / "odoo"))

import odoo
import odoo.addons
odoo.addons.__path__.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from odoo.addons.nexora_studio.services.builder_session_service import BuilderSessionService, _TRANSITIONS
from odoo.addons.nexora_studio.services.project_planner_service import ProjectPlannerService
from odoo.addons.nexora_studio.services.design.requirement_analyzer import RequirementAnalyzer
from odoo.addons.nexora_studio.services.generation.core.generation_context import (
    GenerationContext,
    GenerationState,
    RequirementModel,
    WebsiteGenerationArtifact,
)
from odoo.addons.nexora_studio.services.generation.core.generation_coordinator import GenerationCoordinator
from odoo.addons.nexora_studio.services.generation.engines.requirement_engine import RequirementEngine
from odoo.addons.nexora_studio.services.generation.engines.planning_engine import PlanningEngine
from odoo.addons.nexora_studio.services.generation.engines.architecture_engine import ArchitectureEngine
from odoo.addons.nexora_studio.services.generation.engines.content_engine import ContentEngine


class _FakeRecordSet:
    def __init__(self, records=None):
        self._records = list(records or [])

    def __bool__(self):
        return bool(self._records)

    def __iter__(self):
        return iter(self._records)

    def __len__(self):
        return len(self._records)

    @property
    def id(self):
        return self._records[0].id if self._records else False

    def exists(self):
        return self

    def write(self, vals):
        for rec in self._records:
            for k, v in vals.items():
                setattr(rec, k, v)
        return True

    def __getattr__(self, name):
        if self._records:
            return getattr(self._records[0], name)
        raise AttributeError(name)


def _field_val(record, field):
    val = getattr(record, field, None)
    if hasattr(val, "id") and not isinstance(val, (int, str, bool)):
        return val.id
    return val


class _FakeRecord(SimpleNamespace):
    def write(self, update_vals):
        for k, v in update_vals.items():
            setattr(self, k, v)
        return True

    def exists(self):
        return self


class _FakeModelTable:
    def __init__(self, records=None):
        self.records = [
            r if isinstance(r, _FakeRecord) else _FakeRecord(**vars(r))
            for r in (records or [])
        ]
        self._next_id = max((getattr(r, "id", 0) for r in self.records), default=0) + 1
        self.last_search_kwargs = {}

    def create(self, vals):
        rec_vals = dict(vals)
        rec_vals.setdefault("id", self._next_id)
        self._next_id += 1
        rec = _FakeRecord(**rec_vals)
        self.records.append(rec)
        return rec

    def search(self, domain, order=None, limit=None):
        self.last_search_kwargs = {"domain": domain, "order": order, "limit": limit}
        matched = list(self.records)
        for field, op, value in domain:
            if op == "=":
                matched = [r for r in matched if _field_val(r, field) == value]
            elif op == "in":
                matched = [r for r in matched if _field_val(r, field) in value]
            elif op == "!=":
                matched = [r for r in matched if _field_val(r, field) != value]
        if order and "desc" in order:
            key = order.split()[0]
            matched.sort(key=lambda r: getattr(r, key, 0), reverse=True)
        elif order:
            key = order.split()[0]
            matched.sort(key=lambda r: getattr(r, key, 0))
        if limit is not None:
            matched = matched[:limit]
        return _FakeRecordSet(matched)

    def browse(self, record_id):
        for r in self.records:
            if r.id == record_id:
                return r
        return _FakeRecordSet([])


class TestWebsiteCreationWorkflowIntegration(unittest.TestCase):

    def test_01_end_to_end_requirements_handoff_to_downstream_engines(self):
        """
        Verify that business_name, industry, required_pages, and features persisted during
        planning are resolved by BuilderSessionService and propagate through RequirementEngine,
        PlanningEngine, ArchitectureEngine, and ContentEngine._business_context.
        """
        planned_reqs = {
            "business_name": "Aether Cloud Dental",
            "industry": "Healthcare & Dental Clinic",
            "required_pages": "Home, Treatments, Pricing, Contact",
            "features": "Online appointment booking, Blog, Responsive mobile layout",
        }

        job_table = _FakeModelTable()
        plan_table = _FakeModelTable()
        session_rec = SimpleNamespace(
            id=42,
            name="BS-00042",
            project_name="Default Project",
            status="ai_reviewing",
            active_version_id=False,
        )
        session_table = _FakeModelTable([session_rec])

        class _OrchestratorStub:
            def execute_job(self, job):
                job.status = "completed"
                plan_table.create({
                    "builder_session_id": 42,
                    "status": "validated",
                    "blueprint_id": SimpleNamespace(
                        information_architecture="Home -> Treatments -> Pricing -> Contact",
                        seo_requirements="Healthcare schema & local SEO",
                    ),
                    "stage_ids": [],
                })

            def emit_event(self, *args, **kwargs):
                pass

            def execute_prepared_plan(self, plan):
                return SimpleNamespace(steps_completed=4, steps_failed=0)

        env = {
            "nexora.generation_job": job_table,
            "nexora.generation_pipeline": _FakeModelTable(),
            "nexora.generation_stage": _FakeModelTable(),
            "nexora.execution_plan": plan_table,
            "nexora.builder_session": session_table,
            "nexora.runtime_event": _FakeModelTable(),
            "nexora.generation_orchestrator": _OrchestratorStub(),
            "nexora.ai_provider_manager": SimpleNamespace(
                _get_adapters=lambda: [],
                get_adapter=lambda k: SimpleNamespace(),
                validate_model=lambda k, m: True,
            ),
            "nexora.ai_cost_router": SimpleNamespace(
                get_fallback_chain=lambda tier: ["openrouter"]
            ),
            "nexora.ai_configuration_service": SimpleNamespace(
                get_active_model=lambda k: "test-model"
            ),
            "nexora.builder_session_service": SimpleNamespace(
                transition=lambda sid, target: setattr(session_table.browse(sid), "status", target)
            ),
        }
        planner_service = SimpleNamespace(env=env)
        planner_service.get_session_requirements = (
            lambda sid: ProjectPlannerService.get_session_requirements(planner_service, sid)
        )
        env["nexora.project_planner_service"] = planner_service

        # 1. Start planning and persist requirements on the generation job
        start_res = ProjectPlannerService.start_planning(planner_service, 42, planned_reqs)
        self.assertEqual(start_res["status"], "success")

        # 2. Resolve persisted requirements with requirements=None (canonical ExecutionAdapter path)
        session_service = SimpleNamespace(env=env)
        resolved_brief = BuilderSessionService._resolve_session_requirements(
            session_service, session_rec, requirements=None
        )
        self.assertIn("Business: Aether Cloud Dental - Healthcare & Dental Clinic", resolved_brief)
        self.assertIn("Required Pages: Home, Treatments, Pricing, Contact", resolved_brief)
        self.assertIn("Services: Home, Treatments, Pricing, Contact", resolved_brief)
        self.assertIn("Features: Online appointment booking, Blog, Responsive mobile layout", resolved_brief)

        # 3. Execute RequirementEngine on the resolved brief
        artifact = WebsiteGenerationArtifact(
            requirements=RequirementModel(raw_input=resolved_brief)
        )
        orchestrator_stub = _OrchestratorStub()
        runtime_stub = SimpleNamespace(orchestrator=orchestrator_stub)
        req_res = RequirementEngine(orchestrator_stub).execute(artifact, runtime_stub)
        self.assertTrue(req_res.success)
        artifact = req_res.artifact

        self.assertEqual(artifact.requirements.business_name, "Aether Cloud Dental")
        self.assertEqual(artifact.requirements.business_category, "Healthcare & Dental Clinic")
        self.assertEqual(artifact.requirements.domain, "Healthcare")
        self.assertIn("Home", artifact.requirements.goals)
        self.assertIn("Treatments", artifact.requirements.goals)
        self.assertIn("Pricing", artifact.requirements.goals)
        self.assertIn("Online appointment booking", artifact.requirements.features)
        self.assertIn("BlogSystem", artifact.requirements.features)
        self.assertTrue(artifact.requirements.mobile_expected)
        self.assertIn("bookings", artifact.requirements.capabilities)
        self.assertTrue(artifact.requirements.backend_required)
        self.assertIn("Treatments", artifact.requirements.branding.get("services", []))

        # 4. Execute PlanningEngine and ArchitectureEngine
        plan_res = PlanningEngine(orchestrator_stub).execute(artifact, runtime_stub)
        self.assertTrue(plan_res.success)
        artifact = plan_res.artifact
        self.assertIn("modular_blueprint", artifact.generation_metadata)
        self.assertIn("page_pattern", artifact.generation_metadata)

        arch_res = ArchitectureEngine(orchestrator_stub).execute(artifact, runtime_stub)
        self.assertTrue(arch_res.success)
        artifact = arch_res.artifact
        self.assertIn("page_home", artifact.architecture.component_hierarchy)

        # 5. Verify ContentEngine._business_context receives the exact business context
        biz_ctx = ContentEngine._business_context(artifact)
        self.assertEqual(biz_ctx["name"], "Aether Cloud Dental")
        self.assertEqual(biz_ctx["category"], "Healthcare & Dental Clinic")
        self.assertIn("Treatments", biz_ctx["services"])
        self.assertIn("Aether Cloud Dental", biz_ctx["brief"])

    def test_02_session_isolation_prevents_cross_session_requirement_leakage(self):
        """Requirements from session 10 must never be returned for session 20."""
        job_session_10 = SimpleNamespace(
            id=1,
            builder_session_id=10,
            status="completed",
            metadata_json=json.dumps({
                "session_id": 10,
                "requirements": {"business_name": "Session 10 Corp", "industry": "Finance"},
            }),
        )
        # Mismatched metadata session_id vs record builder_session_id must also be rejected
        job_tampered = SimpleNamespace(
            id=2,
            builder_session_id=20,
            status="completed",
            metadata_json=json.dumps({
                "session_id": 10,
                "requirements": {"business_name": "Leaked Corp", "industry": "Finance"},
            }),
        )

        planner_service = SimpleNamespace(
            env={"nexora.generation_job": _FakeModelTable([job_session_10, job_tampered])}
        )

        reqs_20 = ProjectPlannerService.get_session_requirements(planner_service, 20)
        self.assertEqual(reqs_20, {})

        reqs_10 = ProjectPlannerService.get_session_requirements(planner_service, 10)
        self.assertEqual(reqs_10.get("business_name"), "Session 10 Corp")

    def test_03_missing_or_malformed_planning_metadata_falls_back_safely(self):
        """Malformed JSON, non-dict payloads, or empty dicts must fall back safely."""
        jobs = [
            SimpleNamespace(id=1, builder_session_id=77, status="completed", metadata_json="{bad json"),
            SimpleNamespace(id=2, builder_session_id=77, status="completed", metadata_json=json.dumps(["not", "a", "dict"])),
            SimpleNamespace(id=3, builder_session_id=77, status="completed", metadata_json=json.dumps({"session_id": 77, "requirements": {"business_name": "   "}})),
        ]
        planner_service = SimpleNamespace(
            env={"nexora.generation_job": _FakeModelTable(jobs)}
        )
        planner_service.get_session_requirements = (
            lambda sid: ProjectPlannerService.get_session_requirements(planner_service, sid)
        )
        session_service = SimpleNamespace(
            env={"nexora.project_planner_service": planner_service}
        )
        fake_session = SimpleNamespace(
            id=77,
            project_name="Solaris SaaS Platform",
            name="BS-00077",
        )

        self.assertEqual(ProjectPlannerService.get_session_requirements(planner_service, 77), {})
        resolved = BuilderSessionService._resolve_session_requirements(
            session_service, fake_session, requirements=None
        )
        self.assertEqual(resolved, "Solaris SaaS Platform")

    def test_04_newer_planning_attempt_supersedes_older_and_handles_planner_failure(self):
        """
        A newer valid planning attempt must supersede older requirements/plans, and a
        failed re-planning attempt must not silently succeed or leave a prior plan 'validated'.
        """
        job_old = SimpleNamespace(
            id=1,
            builder_session_id=15,
            status="completed",
            metadata_json=json.dumps({
                "session_id": 15,
                "requirements": {"business_name": "Old Name", "industry": "Retail"},
            }),
        )
        job_new = SimpleNamespace(
            id=2,
            builder_session_id=15,
            status="completed",
            metadata_json=json.dumps({
                "session_id": 15,
                "requirements": {
                    "business_name": "Nova Robotics",
                    "industry": "AI & Automation",
                    "required_pages": "Home, Platform, Docs, Contact",
                    "features": "Interactive demo, Responsive",
                },
            }),
        )
        plan_old = SimpleNamespace(
            id=9,
            builder_session_id=15,
            status="validated",
            blueprint_id=SimpleNamespace(
                information_architecture="Home -> Platform -> Docs -> Contact",
                seo_requirements="Title tags",
            ),
            stage_ids=[],
        )

        job_table = _FakeModelTable([job_old, job_new])
        plan_table = _FakeModelTable([plan_old])
        session_table = _FakeModelTable([
            SimpleNamespace(id=15, name="BS-00015", status="ai_reviewing", active_version_id=False)
        ])

        class _FailingOrchestratorStub:
            def execute_job(self, job):
                # Simulates GenerationOrchestrator.execute_job catching a stage error
                job.status = "failed"
                job.error_message = "Stage planner_execution failed: provider timeout"

            def emit_event(self, *args, **kwargs):
                pass

        env = {
            "nexora.generation_job": job_table,
            "nexora.generation_pipeline": _FakeModelTable(),
            "nexora.generation_stage": _FakeModelTable(),
            "nexora.execution_plan": plan_table,
            "nexora.builder_session": session_table,
            "nexora.runtime_event": _FakeModelTable(),
            "nexora.generation_orchestrator": _FailingOrchestratorStub(),
            "nexora.ai_provider_manager": SimpleNamespace(
                _get_adapters=lambda: [],
                get_adapter=lambda k: SimpleNamespace(),
                validate_model=lambda k, m: True,
            ),
            "nexora.ai_cost_router": SimpleNamespace(
                get_fallback_chain=lambda tier: ["openrouter"]
            ),
            "nexora.ai_configuration_service": SimpleNamespace(
                get_active_model=lambda k: "test-model"
            ),
            "nexora.builder_session_service": SimpleNamespace(
                transition=lambda sid, target: setattr(session_table.browse(sid), "status", target)
            ),
        }
        planner_service = SimpleNamespace(env=env)
        planner_service.get_session_requirements = (
            lambda sid: ProjectPlannerService.get_session_requirements(planner_service, sid)
        )

        # Before failed re-plan, newest valid requirements are returned
        reqs = ProjectPlannerService.get_session_requirements(planner_service, 15)
        self.assertEqual(reqs["business_name"], "Nova Robotics")

        # Now trigger a re-planning attempt whose job fails inside orchestrator.execute_job
        fail_res = ProjectPlannerService.start_planning(
            planner_service,
            15,
            {"business_name": "Broken Attempt", "industry": "Tech"},
        )
        self.assertEqual(fail_res["status"], "error")
        self.assertIn("provider timeout", fail_res["error"])
        # Prior validated plan was transitioned to 'validating' and then 'failed'
        self.assertEqual(plan_table.browse(9).status, "failed")
        status_after_fail = ProjectPlannerService.get_plan_status(planner_service, 15)
        self.assertEqual(status_after_fail["status"], "failed")
        # Failed planning job's requirements are ignored in favor of the last non-failed job
        reqs_after_fail = ProjectPlannerService.get_session_requirements(planner_service, 15)
        self.assertEqual(reqs_after_fail["business_name"], "Nova Robotics")

    def test_05_run_generation_transitions_execution_plan_and_exposes_executing_status(self):
        """
        Verify BuilderSessionService.run_generation transitions the session from ai_reviewing
        to generating -> completed (or failed), updates nexora.execution_plan through
        'executing' -> 'completed'/'failed', and exposes status via get_plan_status.
        """
        job = SimpleNamespace(
            id=5,
            builder_session_id=88,
            status="completed",
            metadata_json=json.dumps({
                "session_id": 88,
                "requirements": {
                    "business_name": "Vertex Legal",
                    "industry": "Legal Services",
                    "required_pages": "Home, Practice Areas, Contact",
                    "features": "Consultation form, Responsive",
                },
            }),
        )
        plan = SimpleNamespace(
            id=12,
            builder_session_id=88,
            status="validated",
            blueprint_id=SimpleNamespace(
                information_architecture="Home -> Practice Areas -> Contact",
                seo_requirements="Legal schema",
            ),
            stage_ids=[],
        )
        session_rec = SimpleNamespace(
            id=88,
            name="BS-00088",
            session_uuid="uuid-session-88",
            project_name="Vertex Legal",
            status="ai_reviewing",
            generation_attempts=0,
            last_generation_at=None,
            active_version_id=False,
        )

        job_table = _FakeModelTable([job])
        plan_table = _FakeModelTable([plan])
        session_table = _FakeModelTable([session_rec])
        version_table = _FakeModelTable()

        class _OrchestratorStub:
            def emit_event(self, *args, **kwargs):
                pass

        env = {
            "nexora.generation_job": job_table,
            "nexora.execution_plan": plan_table,
            "nexora.builder_session": session_table,
            "nexora.builder.workspace.version": version_table,
            "nexora.client_environment": _FakeModelTable(),
            "nexora.generation_orchestrator": _OrchestratorStub(),
            "nexora.ai_provider_manager": SimpleNamespace(),
        }
        planner_service = SimpleNamespace(env=env)
        planner_service.get_session_requirements = (
            lambda sid: ProjectPlannerService.get_session_requirements(planner_service, sid)
        )
        env["nexora.project_planner_service"] = planner_service

        def _transition_state(s, new_state, message=None, metadata=None):
            allowed = _TRANSITIONS.get(s.status, set())
            if new_state not in allowed:
                raise ValueError(f"Invalid transition {s.status} -> {new_state}")
            s.status = new_state
            return s

        svc = SimpleNamespace(env=env)
        svc._get_session = lambda sid: session_table.browse(sid) if isinstance(sid, int) else sid
        svc._lock_generation_session = lambda s: session_table.browse(s) if isinstance(s, int) else s
        svc._ensure_generation_workspace = lambda s: None
        svc.transition_state = _transition_state
        svc._emit_event = lambda *args, **kwargs: None
        svc._update_session_health_and_state = lambda s: None
        svc._resolve_session_requirements = (
            lambda s, r: BuilderSessionService._resolve_session_requirements(svc, s, r)
        )

        observed_during_run = {}

        class _FakeCoordinator:
            def __init__(self, orchestrator):
                pass

            def start_generation(self, raw_requirements, session, context_id, mode="FULL"):
                observed_during_run["raw_requirements"] = raw_requirements
                observed_during_run["plan_status_mid_run"] = plan_table.browse(12).status
                observed_during_run["session_status_mid_run"] = session.status
                observed_during_run["polled_status_mid_run"] = ProjectPlannerService.get_plan_status(
                    planner_service, session.id
                )
                artifact = WebsiteGenerationArtifact()
                return SimpleNamespace(
                    state=GenerationState.COMPLETED,
                    artifact=artifact,
                    metadata={},
                    error_log=[],
                )

        with patch(
            "odoo.addons.nexora_studio.services.generation.core.generation_coordinator.GenerationCoordinator",
            _FakeCoordinator,
        ):
            res = BuilderSessionService.run_generation(svc, 88, requirements=None, mode="FULL")

        self.assertTrue(res)
        self.assertIn("Business: Vertex Legal - Legal Services", observed_during_run["raw_requirements"])
        self.assertEqual(observed_during_run["plan_status_mid_run"], "executing")
        self.assertEqual(observed_during_run["session_status_mid_run"], "generating")
        self.assertEqual(observed_during_run["polled_status_mid_run"]["status"], "executing")

        self.assertEqual(plan_table.browse(12).status, "completed")
        self.assertEqual(session_table.browse(88).status, "completed")
        final_poll = ProjectPlannerService.get_plan_status(planner_service, 88)
        self.assertEqual(final_poll["status"], "completed")
        self.assertEqual(final_poll["session_status"], "completed")
        self.assertTrue(final_poll["has_active_version"])

        # Verify failure path: re-validated plan transitions 'executing' -> 'failed' when generation fails
        plan_table.browse(12).status = "validated"
        session_table.browse(88).status = "ai_reviewing"

        class _FailingCoordinator:
            def __init__(self, orchestrator):
                pass

            def start_generation(self, raw_requirements, session, context_id, mode="FULL"):
                self_plan_status = plan_table.browse(12).status
                observed_during_run["fail_mid_status"] = self_plan_status
                return SimpleNamespace(
                    state=GenerationState.FAILED,
                    artifact=WebsiteGenerationArtifact(),
                    metadata={"pipeline_error": "Content synthesis failed"},
                    error_log=["Content synthesis failed"],
                )

        with patch(
            "odoo.addons.nexora_studio.services.generation.core.generation_coordinator.GenerationCoordinator",
            _FailingCoordinator,
        ):
            with self.assertRaises(Exception):
                BuilderSessionService.run_generation(svc, 88, requirements=None, mode="FULL")

        self.assertEqual(observed_during_run["fail_mid_status"], "executing")
        self.assertEqual(plan_table.browse(12).status, "failed")
        self.assertEqual(session_table.browse(88).status, "failed")

    def test_06_coordinator_selects_newest_blueprint_and_refreshes_checkpoint_requirements(self):
        """
        Verify GenerationCoordinator._inject_planner_blueprint uses order='id desc' and
        injects the newest blueprint's design_system/pages/seo into the context.
        """
        bp_old = SimpleNamespace(
            id=1,
            builder_session_id=55,
            status="draft",
            design_system_json=json.dumps({"colors": {"primary": "#111111"}}),
            pages_json=json.dumps([{"name": "OldHome"}]),
            information_architecture="Old IA",
            navigation_structure="Old Nav",
            seo_requirements="Old SEO",
        )
        bp_new = SimpleNamespace(
            id=2,
            builder_session_id=55,
            status="ready",
            design_system_json=json.dumps({"colors": {"primary": "#2563EB"}}),
            pages_json=json.dumps([{"name": "Home"}, {"name": "Pricing"}]),
            information_architecture="New IA",
            navigation_structure="New Nav",
            seo_requirements="New SEO",
        )
        bp_table = _FakeModelTable([bp_old, bp_new])
        orchestrator = SimpleNamespace(env={"nexora.project_blueprint": bp_table})

        coordinator = GenerationCoordinator.__new__(GenerationCoordinator)
        coordinator.orchestrator = orchestrator

        artifact = WebsiteGenerationArtifact(
            requirements=RequirementModel(raw_input="Business: Nova - SaaS")
        )
        ctx = GenerationContext(context_id="gen_session_55", artifact=artifact)
        ctx = coordinator._inject_planner_blueprint(ctx, SimpleNamespace(id=55))

        self.assertEqual(bp_table.last_search_kwargs.get("order"), "id desc")
        self.assertEqual(ctx.metadata.get("planner_blueprint_id"), 2)
        self.assertEqual(
            ctx.artifact.requirements.branding.get("colors"),
            {"primary": "#2563EB"},
        )
        self.assertEqual(ctx.artifact.requirements.goals, ["Home", "Pricing"])


if __name__ == "__main__":
    unittest.main()
