"""F04: actual coordinator/F03 service/event owners; synthetic evidence only."""
import importlib.util
import json
import socket
import subprocess
import sys
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[4]
spec=importlib.util.spec_from_file_location('f04_f03_fixture',Path(__file__).with_name('test_canonical_save_completion.py'))
prior=importlib.util.module_from_spec(spec);spec.loader.exec_module(prior)
from odoo.addons.nexora_studio.services.generation.core.generation_context import GenerationContext,Content,ValidationReport
from odoo.addons.nexora_studio.services.generation.core.review_diagnostics import artifact_identity,structured_findings

FINDING={'requirement_code':'artwork','page':'/','section':'Hero',
         'correction':'Use the supplied artwork.','observed_result':'passed'}
POISON='synthetic-private-prompt password=do-not-retain'


class ReviewConsistency(unittest.TestCase):
    def exercise(self,decision,*,mode='FULL',fault=None,evidence_change=None,artifact_change=None):
        fixture=prior.Fixture(mode=mode,fault=fault)
        fixture.artifact=fixture.artifact.evolve(content=Content(pages={
            '/':{'sections':[{'type':'Hero','body':'Synthetic artwork demonstration.'}]}}))
        if artifact_change: fixture.artifact=artifact_change(fixture.artifact)
        fixture.service._resolve_session_requirements=lambda *a:fixture.artifact.requirements.raw_input or 'Synthetic F04'
        evaluations=[]
        def route(task_type,prompt,parameters):
            fixture.calls.append(task_type)
            if task_type=='supervisor_prepare': return {'response':'{"is_valid":true}'}
            evaluations.append(json.loads(prompt))
            value=decision[len(evaluations)-1] if isinstance(decision,list) else decision
            return {'response':json.dumps(value)}
        fixture.orchestrator.route_request=route
        original=GenerationContext.get_supervisor_evidence
        def evidence(context):
            value=original(context)
            return evidence_change(value) if evidence_change else value
        with patch.object(GenerationContext,'get_supervisor_evidence',evidence):
            result=fixture.run(action=mode=='FULL')
        return result,fixture,evaluations

    def assert_invalid(self,result,fixture):
        self.assertEqual(result['status'],'error')
        review=result['review']
        self.assertEqual(review['decision'],'failed');self.assertEqual(review['reason'],'invalid_contract')
        self.assertFalse(review['contract_valid']);self.assertEqual(review['artifact_review_state'],'unevaluated')
        self.assertEqual(fixture.calls,['supervisor_prepare','supervisor_evaluate'])
        self.assertNotIn('generation-completed',[p['event'] for p in fixture.stream])
        self.assertNotEqual(fixture.session.active_version_id.approval_status,'approved')
        self.assertNotIn(POISON,json.dumps(result))

    def test_true_with_each_unsuccessful_result_cannot_approve(self):
        for observed in ('missing','failed','mismatched','unverified'):
            with self.subTest(observed=observed):
                result,fixture,_=self.exercise({'satisfies_requirements':True,'findings':[{**FINDING,'observed_result':observed}]})
                self.assert_invalid(result,fixture)
                self.assertEqual(result['review']['findings'][0]['observed_result'],observed)
                self.assertEqual(result['review']['findings_source'],'supervisor')

    def test_true_with_successful_findings_can_be_accepted(self):
        result,fixture,evidence=self.exercise({'satisfies_requirements':True,'findings':[FINDING]})
        self.assertEqual(result['status'],'success');self.assertEqual(result['review']['decision'],'accepted')
        self.assertEqual(fixture.session.active_version_id.approval_status,'approved')
        self.assertEqual(result['review']['artifact_identity'],evidence[0]['artifact_identity'])

    def test_false_with_successful_findings_stays_rejected(self):
        result,fixture,_=self.exercise({'satisfies_requirements':False,'findings':[FINDING]})
        self.assertEqual(result['status'],'error');self.assertEqual(result['review']['reason'],'rejected_no_instruction')
        self.assertTrue(result['review']['contract_valid']);self.assertEqual(fixture.session.active_version_id.approval_status,'rejected')

    def test_missing_observed_result_defaults_to_unverified_not_success(self):
        finding={k:v for k,v in FINDING.items() if k!='observed_result'}
        result,fixture,_=self.exercise({'satisfies_requirements':True,'findings':[finding]})
        self.assert_invalid(result,fixture)
        self.assertEqual(result['review']['findings'][0]['observed_result'],'unverified')

    def test_unknown_null_or_malformed_results_are_invalid_contracts(self):
        for observed in ('unknown','success',None,True,[],{}):
            with self.subTest(observed=observed):
                result,fixture,_=self.exercise({'satisfies_requirements':True,'findings':[{**FINDING,'observed_result':observed}]})
                self.assert_invalid(result,fixture)

    def test_positive_summary_cannot_request_a_correction(self):
        result,fixture,_=self.exercise({'satisfies_requirements':True,'findings':[FINDING],
                                      'improvement_instruction':'Correct the artwork.'})
        self.assert_invalid(result,fixture)

    def test_absent_or_malformed_deterministic_evidence_is_not_verified(self):
        for replacement in (None,{}, {'checks':[]}, {'passed':'true','checks':[]},
                            {'passed':1,'checks':[]},{'passed':True},
                            {'passed':True,'checks':[{'code':'artwork'}]},
                            {'passed':True,'checks':[{'code':'unknown','passed':True}]},
                            {'passed':True,'checks':[{'code':'artwork','passed':False}]}):
            with self.subTest(replacement=replacement):
                result,fixture,_=self.exercise({'satisfies_requirements':True,'findings':[FINDING]},
                    evidence_change=lambda value:{**value,'observable_requirements':replacement})
                self.assert_invalid(result,fixture)

    def test_optional_review_gaps_remain_disclosed_without_becoming_findings(self):
        def coverage(artifact):
            return artifact.evolve(validation=ValidationReport(issues=[{
                'type':'warning','category':'review_coverage','code':'native_review_unavailable',
                'reviewer':'mcp.brand_reviewer'}]))
        result,fixture,evidence=self.exercise({'satisfies_requirements':True,'findings':[]},artifact_change=coverage)
        self.assertEqual(result['status'],'success')
        self.assertEqual(evidence[0]['native_review_coverage'],[{'code':'native_review_unavailable','reviewer':'mcp.brand_reviewer'}])
        self.assertEqual(result['review']['findings'],[])

    def test_passed_artwork_finding_cannot_replace_missing_profile_requirement(self):
        result,fixture,_=self.exercise({'satisfies_requirements':True,'findings':[FINDING]},
            artifact_change=lambda a:a.evolve(requirements=replace(a.requirements,raw_input='Two fictional dentist profiles.')))
        self.assertEqual(result['status'],'error');self.assertEqual(result['review']['reason'],'observable_requirements_failed')
        self.assertNotEqual(fixture.session.active_version_id.approval_status,'approved')

    def test_unknown_requirement_or_other_page_is_not_valid_evidence(self):
        for change in ({'requirement_code':'unknown_requirement'}, {'requirement_code':[]},
                       {'page':'/other'}, {'section':{}}, {'artifact_identity':'another-artifact'}):
            with self.subTest(change=change):
                result,fixture,_=self.exercise({'satisfies_requirements':True,'findings':[{**FINDING,**change}]})
                self.assert_invalid(result,fixture)

    def test_stale_artifact_observation_still_fails_existing_identity_gate(self):
        def changed(artifact):
            old=artifact_identity(artifact)
            return artifact.evolve(content=Content(pages={'/':{'sections':[{'type':'Hero','body':'Changed artifact.'}]}}),
                generation_metadata={'rendered_artifact_identity':old},
                validation=ValidationReport(browser_validation={'ran':True,'identity_verified':True,'artifact_identity':old}))
        result,fixture,evidence=self.exercise({'satisfies_requirements':True,'findings':[FINDING]},artifact_change=changed)
        self.assertEqual(result['status'],'error');self.assertEqual(result['review']['reason'],'observable_requirements_failed')
        self.assertNotEqual(evidence[0]['artifact_identity'],evidence[0]['browser_identity'])

    def test_empty_current_page_catalog_cannot_validate_another_page(self):
        result,fixture,_=self.exercise({'satisfies_requirements':True,'findings':[FINDING]},
            artifact_change=lambda a:a.evolve(content=Content()))
        self.assert_invalid(result,fixture)
        # A trace-only caller without a page catalog keeps its existing
        # bounded diagnostics contract; it does not establish page validity.
        self.assertEqual(structured_findings([FINDING])[0]['page'],'/')

    def test_rejection_instructions_keep_existing_bounded_correction_path(self):
        rejected={'satisfies_requirements':False,'findings':[{**FINDING,'observed_result':'missing'}],
                  'improvement_instruction':'Correct / Hero artwork.'}
        result,fixture,evidence=self.exercise([rejected,{'satisfies_requirements':True,'findings':[FINDING]}])
        self.assertEqual(result['status'],'success');self.assertEqual(fixture.calls.count('supervisor_evaluate'),2)
        self.assertEqual(len(evidence),2)

    def test_exhaustion_still_stops_after_three_evaluated_executions(self):
        rejected={'satisfies_requirements':False,'findings':[{**FINDING,'observed_result':'missing'}],
                  'improvement_instruction':'Correct / Hero artwork.'}
        result,fixture,evidence=self.exercise(rejected)
        self.assertEqual(result['review']['reason'],'budget_exhausted')
        self.assertEqual(len(evidence),3);self.assertEqual(fixture.calls.count('supervisor_evaluate'),3)
        self.assertEqual(result['review']['artifact_review_state'],'reviewed_rejected')

    def test_diagnostics_are_bounded_sanitized_and_do_not_invent_instructions(self):
        result,fixture,_=self.exercise({'satisfies_requirements':True,'findings':[
            {**FINDING,'observed_result':'missing','correction':POISON} for _ in range(20)]})
        self.assert_invalid(result,fixture)
        self.assertFalse(result['review']['instruction_available'])
        self.assertEqual(result['review']['findings_count'],20)
        self.assertLess(len(json.dumps(result['review'])),9000)
        for item in result['review']['findings']:
            self.assertEqual(item['correction'],'Use relevant artwork and keep its labels visible.')

    def test_f03_save_failure_remains_persistence_error_after_consistent_acceptance(self):
        result,fixture,_=self.exercise({'satisfies_requirements':True,'findings':[FINDING]},fault='create_value')
        self.assertEqual(result['error_code'],'canonical_persistence_failed')
        self.assertEqual(result['review']['decision'],'accepted')
        self.assertEqual(fixture.session.active_version_id.id,10)
        self.assertEqual(fixture.cr.state['versions'],fixture.old)
        self.assertNotIn('generation-completed',[p['event'] for p in fixture.stream])

    def test_manual_and_mutation_do_not_acquire_evaluation_or_approval(self):
        for mode in ('MANUAL','MUTATION'):
            with self.subTest(mode=mode):
                result,fixture,evidence=self.exercise({'satisfies_requirements':True,'findings':[FINDING]},mode=mode)
                self.assertEqual(evidence,[]);self.assertNotIn('supervisor_evaluate',fixture.calls)
                self.assertNotIn('generation-completed',[p['event'] for p in fixture.stream])
                self.assertNotEqual(fixture.session.active_version_id.approval_status,'approved')

    def test_no_findings_does_not_create_an_exhaustive_review_inventory(self):
        # Empty/default findings are the existing "no reported findings"
        # contract; required deterministic checks remain independent evidence.
        result,fixture,_=self.exercise({'satisfies_requirements':True})
        self.assertEqual(result['status'],'success')


if __name__=='__main__':
    with patch.object(socket.socket,'connect',side_effect=AssertionError('No network')), \
         patch.object(subprocess,'Popen',side_effect=AssertionError('No processes')), \
         patch.object(threading.Thread,'start',side_effect=AssertionError('No threads')), \
         patch('odoo.modules.registry.Registry.new',side_effect=AssertionError('No database')):
        unittest.main()
