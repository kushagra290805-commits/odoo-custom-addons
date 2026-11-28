"""Private handoff from the build owner to the canonical Odoo commit.

Caller must be the build owner. No RPC route, path input, workspace walk, or fallback.
A mismatched or unqualified result never calls the persistence method.
"""
from dataclasses import dataclass
from .react_saved_capture import accept_react_build
from .generated_spa_capture import PROFILE as SPA_PROFILE, accept_spa, check_routes
from .vite_saved_handoff import accept_static_build, UnsupportedBuild

@dataclass(frozen=True)
class BuildScope:
    session_id: int
    project_id: int
    workspace_id: int
    build_id: str
    expected_head: int
    profile: str
    routes: tuple = ()

@dataclass(frozen=True)
class FinishedBuild:
    scope: BuildScope
    exit_code: int
    members: list

def commit_finished_build(session, expected, result):
    """Preserve the originating actor and check scope before committing."""
    if (type(result) is not FinishedBuild or type(expected) is not BuildScope
            or result.scope != expected or type(result.exit_code) is not int or result.exit_code != 0
            or not expected.build_id or (session.id,session.project_id.id,session.workspace_id.id) !=
                (expected.session_id,expected.project_id,expected.workspace_id)):
        raise UnsupportedBuild('Build did not finish for the current save scope.')
    if expected.profile == SPA_PROFILE:
        return session._commit_saved_frontend_package(expected.expected_head,accept_spa(result.members),SPA_PROFILE,check_routes(expected.routes))
    if expected.profile=='react-two-pages-capture-v1':
        return session._commit_saved_react_frontend(expected.expected_head,accept_react_build(result.members))
    if expected.profile=='static-two-pages-v1':
        return session._commit_saved_static_frontend(expected.expected_head,accept_static_build(result.members))
    raise UnsupportedBuild('Build profile is not admitted.')

