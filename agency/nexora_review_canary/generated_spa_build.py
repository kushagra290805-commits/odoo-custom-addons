"""Opt-in stock React build. Export exact Vite output, not a shared dist folder."""
import json
import os
from pathlib import Path
import re
import stat
import subprocess
from tempfile import TemporaryDirectory
from uuid import uuid4
from hashlib import sha256
from base64 import b64encode

from .commit_finished_build import BuildScope, FinishedBuild

PROFILE='react-generated-spa-v1'
_ENTRY=Path(__file__).with_name('build_generated_spa.mjs')
_NAME=re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,95}')
_SRC={'.jsx','.tsx','.js','.ts','.css','.json'}
_MEDIA={'.svg','.png','.jpg','.jpeg','.webp'}
_MAX_INPUT=4_000_000
_MAX_FILE=700_000
_REPARSE=getattr(stat,'FILE_ATTRIBUTE_REPARSE_POINT',0x400)

class GeneratedBuildUnsupported(ValueError):
    pass

def _checked(path):
    meta=path.lstat()
    if path.is_symlink() or getattr(meta,'st_file_attributes',0)&_REPARSE:
        raise GeneratedBuildUnsupported('Linked build input is not supported.')
    return meta

def _read(path,binary=False):
    meta=_checked(path)
    if not stat.S_ISREG(meta.st_mode) or not 0<meta.st_size<=_MAX_FILE:
        raise GeneratedBuildUnsupported('Build input is not supported.')
    with path.open('rb') as stream:
        opened=os.fstat(stream.fileno())
        if (opened.st_dev, opened.st_ino) != (meta.st_dev, meta.st_ino):
            raise GeneratedBuildUnsupported('Build input changed before read.')
        data=stream.read(_MAX_FILE+1)
    after=_checked(path)
    fingerprint=lambda m:(m.st_dev,m.st_ino,m.st_size,m.st_mtime_ns,m.st_ctime_ns)
    if len(data)!=meta.st_size or fingerprint(meta)!=fingerprint(after):
        raise GeneratedBuildUnsupported('Build input changed while being copied.')
    if not binary:
        source=data.decode('utf-8')
        if path.suffix=='.css' and (('@import' in source.casefold() or re.search(r'url\s*\(',source,re.I)) or '\\' in source):
            raise GeneratedBuildUnsupported('External CSS inputs are not supported.')
        if path.suffix in {'.js','.jsx','.ts','.tsx'} and ('import.meta' in source.replace('import.meta.env.DEV','') or '?raw' in source):
            raise GeneratedBuildUnsupported('Indirect generated imports are not supported.')
    return data

def snapshot(root):
    """Copy only known source and media, not project configs or lockfiles."""
    if not stat.S_ISDIR(_checked(root).st_mode) or root.resolve()!=root.absolute():
        raise GeneratedBuildUnsupported('Generated workspace root is not admitted.')
    files={'index.html':_read(root/'index.html')}
    budget=len(files['index.html'])
    for dirname,allowed in (('src',_SRC),('public',_MEDIA)):
        start=root/dirname
        if not start.exists() and dirname=='public':
            continue
        pending=[(start,0)]
        while pending:
            parent,depth=pending.pop()
            if depth>6 or parent.resolve()!=parent or not stat.S_ISDIR(_checked(parent).st_mode):
                raise GeneratedBuildUnsupported('Invalid generated source directory.')
            for i,entry in enumerate(parent.iterdir()):
                if i>=96 or not _NAME.fullmatch(entry.name):
                    raise GeneratedBuildUnsupported('Unsupported generated source name.')
                meta=_checked(entry)
                if stat.S_ISDIR(meta.st_mode):
                    pending.append((entry,depth+1))
                    if len(pending)>64: raise GeneratedBuildUnsupported('Too many source directories.')
                    continue
                if entry.suffix.lower() not in allowed or len(files)>=96:
                    raise GeneratedBuildUnsupported('Unsupported generated source file.')
                data=_read(entry,dirname=='public')
                budget+=len(data)
                if budget>_MAX_INPUT: raise GeneratedBuildUnsupported('Generated workspace exceeds review bounds.')
                files[entry.relative_to(root).as_posix()]=data
    return files

def rendered_digest(files):
    # Existing native browser identity algorithm (src/public paths and digests).
    manifest=[]
    for dirname in ('src','public'):
        manifest += [(name,sha256(raw).hexdigest()) for name,raw in sorted(files.items())
                     if name.startswith(dirname+'/')]
    return sha256(json.dumps(manifest,separators=(',',':')).encode()).hexdigest()

def compile_spa(root, expected_render, scope, *, node, toolchain):
    from .generated_spa_capture import accept_spa,check_routes
    routes=check_routes(scope.routes)
    files=snapshot(Path(root))
    if not expected_render or rendered_digest(files)!=expected_render:
        raise GeneratedBuildUnsupported('The source no longer matches the rendered generation.')
    # Build only the snapshot. Vite cannot pick up project build scripts, .env,
    # PostCSS plugins or package config from the original workspace.
    with TemporaryDirectory(prefix='nexora-build-snapshot-') as tmp:
        private=Path(tmp)
        for rel,raw in files.items():
            if rel.startswith('public/'):
                continue
            at=private/rel
            at.parent.mkdir(parents=True,exist_ok=True)
            at.write_bytes(raw)
        done=subprocess.run([str(node),str(_ENTRY),str(private),str(toolchain)],
            cwd=private, env={k:os.environ[k] for k in ('SystemRoot','TEMP','TMP','USERPROFILE') if k in os.environ},
            capture_output=True,timeout=30,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if done.returncode or not 0<len(done.stdout)<=1_370_000:
        raise GeneratedBuildUnsupported('The stock Vite review build did not finish.')
    members=json.loads(done.stdout)
    # Vite normally copies public assets byte-for-byte. Add the exact snapshot
    # media to the same sealed package without reading another directory.
    for rel,raw in files.items():
        if rel.startswith('public/'):
            members.append({'name':rel[7:], 'type':'asset','digest':sha256(raw).hexdigest(),
                            'blob':b64encode(raw).decode('ascii')})
    accept_spa(members)
    if snapshot(Path(root))!=files:
        raise GeneratedBuildUnsupported('Generation was edited during the review build.')
    return FinishedBuild(BuildScope(scope.session_id,scope.project_id,scope.workspace_id,uuid4().hex,
                                    scope.expected_head,PROFILE,routes),0,members)


def build_for_generation(artifact,runtime,issues,evidence,capture):
    """Only enabled on the explicit Odoo review canary; no generic npm fallback."""
    import shutil
    from odoo.addons.nexora_studio.services.generation.core.generated_review_handoff import SealedGenerationBuild,receive_generated_build
    from odoo.addons.nexora_studio.services.generation.core.review_diagnostics import artifact_identity
    from .vite_saved_handoff import UnsupportedBuild
    from .generated_spa_capture import check_routes
    evidence['ran']=True
    try:
        routes={x.get('path') for x in artifact.architecture.component_hierarchy.values()
                if isinstance(x,dict) and x.get('type')=='page'}
        design=artifact.design or {}
        routes=check_routes(tuple(sorted(routes)))
        if design.get('provider')!='react':
            raise GeneratedBuildUnsupported('The current renderer or routes are not supported.')
        from odoo.addons.nexora_studio.services.design.providers.react_provider import ReactRenderingProvider
        config=Path(artifact.workspace.project_path)/'vite.config.js'
        actual=_read(config).decode('utf-8').replace('\r\n','\n')
        if actual!=ReactRenderingProvider()._generate_vite_config(None):
            raise GeneratedBuildUnsupported('The generated project requires non-stock Vite configuration.')
        node=shutil.which('node')
        toolchain=os.environ.get('NEXORA_SEALED_VITE_TOOLCHAIN')
        if not node or not toolchain or not Path(toolchain).is_absolute():
            raise GeneratedBuildUnsupported('Approved Vite toolchain is not configured.')
        head=runtime.env['nexora.frontend_head'].sudo().search([('session_id','=',capture.session_id)],limit=1)
        scope=BuildScope(capture.session_id,capture.project_id,capture.workspace_id,'pending',head.revision_id.id or 0,PROFILE,routes)
        artifact_id=artifact_identity(artifact)
        render_id=artifact.generation_metadata.get('rendered_files_identity')
        result=compile_spa(artifact.workspace.project_path,render_id,scope,node=node,toolchain=Path(toolchain))
        capture_python=os.environ.get('NEXORA_SEALED_CAPTURE_PYTHON')
        chrome=os.environ.get('NEXORA_SEALED_CHROME')
        if not capture_python or not chrome or not all(Path(n).is_absolute() for n in (capture_python,chrome)):
            raise GeneratedBuildUnsupported('Approved browser worker is not configured.')
        digest=sha256(json.dumps({'members':result.members,'routes':routes},sort_keys=True,separators=(',',':')).encode()).hexdigest()
        worker=Path(__file__).with_name('browser_probe_spa.py')
        check=subprocess.run([capture_python,'-B',str(worker),chrome],
            input=json.dumps({'members':result.members,'routes':routes}).encode('utf8'),capture_output=True,timeout=70,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),
            env={k:os.environ[k] for k in ('SystemRoot','TEMP','TMP','USERPROFILE','ProgramFiles','LOCALAPPDATA') if k in os.environ})
        if check.returncode or len(check.stdout)>512 or json.loads(check.stdout)!={'digest':digest,'captures':2*len(routes)}:
            raise GeneratedBuildUnsupported('Saved output failed the local browser check.')
        receive_generated_build(SealedGenerationBuild(artifact_id,render_id,result),
                                artifact_identity=artifact_id,rendered_files_identity=render_id)
        if capture.event is None:
            raise GeneratedBuildUnsupported('Generated build was not admitted.')
        evidence.update(exit_code=0,build={'success':True,'exit_code':0,'profile':PROFILE,'immutable_output':True,'sealed_captures':2*len(routes)})
    except (OSError,subprocess.SubprocessError,ValueError,UnsupportedBuild):
        evidence.update(failed=True,error='Generated project did not produce a supported sealed build.')
        issues.append({'type':'error','category':'build','message':evidence['error']})
    return evidence

