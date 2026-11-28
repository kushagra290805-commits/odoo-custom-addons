"""No-network regressions for defects observed in Console session 1215.

Run as a standalone script with the existing Odoo Python environment.
These tests do not initialize a registry or run paid inference.
"""
import ast
import json
import subprocess
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
import sys

sys.path.insert(0, 'D:/ODOO/community/odoo')
from odoo.tools import config
import odoo.modules.module as modules
config.parse_config(['-c', 'D:/ODOO/configs/dev.conf'])
modules.initialize_sys_path()
from odoo.addons.nexora_studio.services.generation.engines.code_generation_engine import CodeGenerationEngine
from odoo.addons.nexora_studio.services.design.react_component_library import ReactComponentLibrary


class TestAcceptanceRegressions(unittest.TestCase):
    def setUp(self):
        self.engine = CodeGenerationEngine(MagicMock())
        self.artifact = SimpleNamespace(requirements=SimpleNamespace(
            branding={}, capabilities=['leads'],
            features=['Consultation enquiry with consent; not an appointment booking'],
            raw_input='Consultation enquiry with consent; not an appointment booking'))

    def node(self, script):
        result = subprocess.run(['node', '-e', script], capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)

    def syntax(self, code):
        self.node("const ts=require('D:/ODOO/nexora-console/node_modules/typescript/lib/typescript.js');"
                  + 'const result=ts.transpileModule(' + json.dumps(code) + ",{fileName:'fixture.jsx',reportDiagnostics:true,compilerOptions:{jsx:ts.JsxEmit.ReactJSX,allowJs:true,module:ts.ModuleKind.ESNext}});"
                  + "if(result.diagnostics.some(d=>d.category===ts.DiagnosticCategory.Error))throw Error('Generated JSX syntax failed');")

    def test_enquiry_cta_does_not_promote_negated_booking(self):
        self.assertEqual(self.engine._hero_cta_label(self.artifact), 'Send an enquiry')
        self.artifact.requirements.branding['cta'] = 'Ask about treatment'
        self.assertEqual(self.engine._hero_cta_label(self.artifact), 'Ask about treatment')

    def test_lead_binding_requests_consent_without_scheduling_claim(self):
        code, _ = self.engine._pattern_contactform(
            'BookingContactForm', self.artifact, 'Consultation enquiry', '', None,
            [], ['/contact'], 0, [], page_path='/contact')
        self.assertIn('requireConsent={true}', code)
        self.assertIn('onSubmitLead={submitLead}', code)
        self.assertNotIn('Schedule your visit', code)
        self.assertNotIn('Book Appointment', code)
        self.assertIn('does not book or confirm', code)
        self.syntax(code)

    def test_consultation_price_has_no_invented_billing_period(self):
        self.engine._visual_direction = lambda a: {}
        self.engine._section_items = lambda *a: [
            {'title': 'Consultation', 'price': 'Discuss at consultation', 'body': 'Ask questions'}]
        code, _ = self.engine._pattern_pricing(
            'PricingSection', self.artifact, 'Pricing', '', None, [], ['/contact'], 0, [])
        self.assertIn("period: ''", code)
        self.assertIn('period={plan.period}', code)
        self.assertNotIn('per month', code)
        self.syntax(code)

    def test_standalone_preview_does_not_install_editor_interceptors(self):
        app = self.engine._build_app_entry({'home': {'type': 'page', 'path': '/'}}, self.artifact)
        effect = app.split('React.useEffect(() => {', 1)[1].split('  }, [])', 1)[0]
        effect = effect.replace('import.meta.env.DEV', 'true')
        self.syntax(app)
        self.node("const window = {}; window.parent = window; const document = new Proxy({}, {get(){throw Error('standalone editor interception')}}); (function(){" + effect + "})();")

    def test_required_consent_and_server_failure_do_not_fake_success(self):
        component = ReactComponentLibrary().synthesize_all()['src/components/ContactForm.jsx']
        self.syntax(component)
        handler = component.split('  const handleSubmit = ', 1)[1].split('\n  return (', 1)[0].rstrip().removesuffix(';')
        self.node("""
const assert = require('node:assert/strict');
let accepted=false, calls=0, status=null, errorText='';
const requireConsent=true, isLeadBound=true, submitting=false;
const setErrorText=x=>errorText=x, setStatus=x=>status=x, setSubmitting=()=>{};
const onSubmitLead=async()=>{calls++;throw {code:'CLIENT_NETWORK_ERROR'};};
const leadErrorText=()=> 'Unavailable';
const form={querySelector:id=>id==='#contact-consent'?{checked:accepted}:{value:'synthetic'},reset(){throw Error('must not reset on error');}};
const handler=""" + handler + """;
(async()=>{
 await handler({preventDefault(){},currentTarget:form});
 assert.equal(calls,0); assert.equal(status,'error');
 accepted=true; await handler({preventDefault(){},currentTarget:form});
 assert.equal(calls,1); assert.equal(status,'error'); assert.equal(errorText,'Unavailable');
})().catch(e=>{console.error(e);process.exitCode=1});
""")

    def test_absent_submission_owner_cannot_claim_success(self):
        component = ReactComponentLibrary()._gen_contact_form()
        handler = component.split('  const handleSubmit = ', 1)[1].split('\n  return (', 1)[0].rstrip().removesuffix(';')
        self.node("""
const assert=require('node:assert/strict');
let status=null,errorText='';
const isLeadBound=false,onSubmit=undefined;
const setErrorText=x=>errorText=x,setStatus=x=>status=x;
const handler=""" + handler + """;
(async()=>{await handler({preventDefault(){}});assert.equal(status,'error');assert.match(errorText,/unavailable/);})().catch(e=>{console.error(e);process.exitCode=1});
""")

    def test_generation_does_not_issue_client_credentials(self):
        source = Path(__file__).parents[1] / 'services/builder_session_service.py'
        tree = ast.parse(source.read_text(encoding='utf-8'))
        owner = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == 'run_generation')
        self.assertFalse(any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                             and n.func.attr == 'issue_client_api_token' for n in ast.walk(owner)))

    def test_preview_prepare_does_not_access_client_registry(self):
        from odoo.addons.nexora_studio.services.launchers.vite_launcher import ViteLauncher
        import tempfile
        from unittest.mock import patch
        with tempfile.TemporaryDirectory(dir='D:/ODOO/scratch') as directory:
            subject = SimpleNamespace(validate=lambda _: {'valid': True, 'dependencies_checked': {'npm': 'npm'}}, env=MagicMock())
            with patch.dict('os.environ', {'NEXORA_CLIENT_API_TOKEN': 'isolated-fixture-only'}):
                result = ViteLauncher.prepare(subject, directory, 3000, None)
            subject.env.__getitem__.assert_not_called()
            self.assertNotIn('NEXORA_CLIENT_API_TOKEN', result['env'])

    def test_theme_history_emits_declared_version_events(self):
        source = Path(__file__).parents[1] / 'services/builder_session_service.py'
        tree = ast.parse(source.read_text(encoding='utf-8'))
        expected = {'apply_theme_mutation': 'version.committed', 'undo_mutation': 'version.restored', 'redo_mutation': 'version.restored'}
        seen = set()
        for function in (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name in expected):
            seen.add(function.name)
            events = [n.args[1].value for n in ast.walk(function) if isinstance(n, ast.Call)
                      and isinstance(n.func, ast.Attribute) and n.func.attr == '_emit_event'
                      and len(n.args)>1 and isinstance(n.args[1], ast.Constant)]
            self.assertIn(expected[function.name], events)
        self.assertEqual(seen, set(expected))


if __name__ == '__main__':
    unittest.main()
