"""Private, request-local generated-frontend build receipt. No paths or RPC inputs."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import re

class UnsupportedBuild(ValueError):
    pass

_slot = ContextVar('nexora_review_generation_receipt', default=None)
_DIGEST = re.compile(r'[0-9a-f]{64}')

@dataclass(frozen=True)
class SealedGenerationBuild:
    artifact_identity: str
    rendered_files_identity: str
    receipt: object

@dataclass
class Capture:
    session_id: int
    project_id: int
    workspace_id: int
    event: object = None

@contextmanager
def generation_review_capture(session, enabled):
    capture = Capture(session.id, session.project_id.id, session.workspace_id.id) if enabled else None
    token = _slot.set(capture)
    try:
        yield capture
    finally:
        _slot.reset(token)

def receive_generated_build(raw, *, artifact_identity, rendered_files_identity):
    """Only the actual build adapter can produce the typed, in-process proof."""
    capture = _slot.get()
    if capture is None:
        return
    capture.event = None
    from odoo.addons.nexora_review_canary.commit_finished_build import BuildScope, FinishedBuild
    from odoo.addons.nexora_review_canary.react_saved_capture import accept_react_build
    from odoo.addons.nexora_review_canary.vite_saved_handoff import UnsupportedBuild as InvalidMembers
    from odoo.addons.nexora_review_canary.generated_spa_capture import PROFILE as SPA_PROFILE, accept_spa
    if type(raw) is not SealedGenerationBuild or type(raw.receipt) is not FinishedBuild:
        return
    receipt = raw.receipt
    scope = receipt.scope
    if (type(scope) is not BuildScope or scope.profile not in ('react-two-pages-capture-v1', SPA_PROFILE)
            or (scope.session_id, scope.project_id, scope.workspace_id) !=
                (capture.session_id, capture.project_id, capture.workspace_id)
            or type(receipt.exit_code) is not int or receipt.exit_code != 0
            or not isinstance(scope.build_id,str) or not scope.build_id
            or not isinstance(artifact_identity,str) or not _DIGEST.fullmatch(artifact_identity)
            or not isinstance(rendered_files_identity,str) or not _DIGEST.fullmatch(rendered_files_identity)
            or raw.artifact_identity != artifact_identity or raw.rendered_files_identity != rendered_files_identity):
        return
    # Validate the exact bounded output, and copy it so the producing adapter
    # cannot overwrite the accepted bytes before the canonical commit.
    try:
        (accept_spa if scope.profile == SPA_PROFILE else accept_react_build)(receipt.members)
    except InvalidMembers:
        return
    members = [dict(item) for item in receipt.members]
    capture.event = SealedGenerationBuild(artifact_identity, rendered_files_identity,
                                          FinishedBuild(scope,0,members))

def current_capture():
    return _slot.get()

def reset_generated_build():
    capture = _slot.get()
    if capture is not None:
        capture.event = None

def generated_build_pair(capture, *, artifact_identity, rendered_files_identity, browser, final):
    """Legacy dist paths and old browser evidence never qualify a saved review."""
    if (capture is None or capture.event is None or
            capture.event.artifact_identity != artifact_identity or
            capture.event.rendered_files_identity != rendered_files_identity or
            browser.get('artifact_identity') != artifact_identity or
            browser.get('identity_verified') is not True or browser.get('ran') is not True or
            browser.get('failed') is True or final.get('accepted') is not True):
        raise UnsupportedBuild('Generated frontend has no current sealed build for visual review.')
    receipt = capture.event.receipt
    capture.event = None
    return receipt.scope, receipt
