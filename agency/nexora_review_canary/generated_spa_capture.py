"""Read and render the supported generated SPA package, never a live origin."""
import re
from base64 import b64decode,b64encode
from hashlib import sha256
from .vite_saved_handoff import UnsupportedBuild

PROFILE='react-generated-spa-v1'
BASE='https://saved-generated.invalid/'
_SCRIPT=re.compile(r'assets/[A-Za-z0-9_-]{1,100}\.js')
_SEG=r'[A-Za-z0-9][A-Za-z0-9_.-]{0,95}'
_MEDIA=re.compile(rf'(?:{_SEG}/){{0,6}}{_SEG}\.(svg|png|jpg|jpeg|webp)',re.I)
_ROUTE=re.compile(r'/(?:[A-Za-z0-9_-]{1,60}(?:/[A-Za-z0-9_-]{1,60}){0,3})?')

def check_routes(routes):
    if type(routes) not in (tuple,list) or not 1<=len(routes)<=6 or any(type(path) is not str or not _ROUTE.fullmatch(path) for path in routes) or routes[0]!='/' or len(set(routes))!=len(routes):
        raise UnsupportedBuild('Invalid generated routes.')
    return tuple(routes)
_MIME={'svg':'image/svg+xml','png':'image/png','jpg':'image/jpeg','jpeg':'image/jpeg','webp':'image/webp'}

def kind(name):
    if name=='index.html':return 'text/html'
    if name=='site.css':return 'text/css'
    if _SCRIPT.fullmatch(name):return 'text/javascript'
    m=_MEDIA.fullmatch(name)
    if m:return _MIME[m.group(1).lower()]
    raise UnsupportedBuild('Unsupported generated build member.')

def check_spa_files(files):
    if not {'index.html','site.css'}<=files.keys() or len(files)>28:
        raise UnsupportedBuild('Generated build is incomplete.')
    kinds=[kind(name) for name in files]
    if kinds.count('text/javascript')!=1:
        raise UnsupportedBuild('Single generated entry bundle required.')
    if sum(len(x) for x in files.values())>1_800_000:
        raise UnsupportedBuild('Generated package is too large.')
    for name,value in files.items():
        mime=kind(name)
        limit=900_000 if mime=='text/javascript' else 550_000 if mime.startswith('image/') else 80_000
        if type(value) is not bytes or not 0<len(value)<=limit:
            raise UnsupportedBuild('Generated package member exceeds its limit.')
        if mime.startswith('text/'):
            value.decode('utf-8')

def accept_spa(members):
    if type(members) is not list or not 3<=len(members)<=28:
        raise UnsupportedBuild('Unsupported generated package shape.')
    files={}
    try:
        for item in members:
            if type(item) is not dict or set(item)!={'name','type','digest','blob'}:
                raise ValueError('Invalid member')
            name,typ,digest,encoded=(item[k] for k in ('name','type','digest','blob'))
            if type(name) is not str or name in files or type(encoded) is not str or len(encoded)>1_200_000:
                raise ValueError('Invalid member')
            if typ!=('chunk' if kind(name)=='text/javascript' else 'asset'):
                raise ValueError('Invalid member')
            raw=b64decode(encoded,validate=True)
            if b64encode(raw).decode('ascii')!=encoded or sha256(raw).hexdigest()!=digest:
                raise ValueError('Invalid member digest')
            files[name]=raw
        check_spa_files(files)
    except (ValueError,TypeError,UnicodeError) as exc:
        raise UnsupportedBuild('Generated build package failed validation.') from exc
    return files

def capture_spa(browser,files,expected_identity,current_identity,expected_headings=None,*,routes=('/','/details')):
    check_spa_files(files)
    slugs=[p[1:] for p in check_routes(routes)]
    docs=set(slugs)
    if docs & files.keys():
        raise UnsupportedBuild('Generated page and asset paths overlap.')
    js=next(n for n in files if kind(n)=='text/javascript')
    csp=(f"sandbox allow-scripts; default-src 'none'; script-src {BASE}{js}; "
         f"style-src {BASE}site.css 'unsafe-inline'; img-src {BASE.rstrip('/')} data:; "
         "connect-src 'none'; object-src 'none'; frame-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
    out=[]
    for viewport in ((1280,900),(390,844)):
        with_context=browser.new_context(viewport=dict(zip(('width','height'),viewport)))
        try:
            seen=set()
            errors=[]
            def handle(route):
                url=route.request.url
                slug=url[len(BASE):] if url.startswith(BASE) else None
                requested='index.html' if slug in docs and route.request.resource_type=='document' else slug
                if route.request.method!='GET' or requested not in files or (route.request.resource_type=='document' and slug not in docs):
                    # Provider-generated remote fonts use browser fallback in this local-only review.
                    if not (url.startswith('https://fonts.googleapis.com/') and route.request.resource_type=='stylesheet'):
                        errors.append('Unexpected browser dependency')
                    route.abort()
                    return
                seen.add(requested)
                route.fulfill(body=files[requested],content_type=kind(requested),headers={
                  'Content-Security-Policy':csp,'Access-Control-Allow-Origin':'null',
                  'X-Content-Type-Options':'nosniff','Cache-Control':'no-store'})
            with_context.route('**/*',handle)
            page=with_context.new_page()
            page.on('pageerror',lambda _:errors.append('Page runtime error'))
            for slug in slugs:
                if current_identity()!=expected_identity:raise RuntimeError('Saved revision changed')
                seen.clear()
                page.goto(BASE+slug,wait_until='load',timeout=6500)
                h=page.get_by_role('heading',level=1).first
                h.wait_for(state='visible',timeout=5000)
                if expected_headings and h.text_content()!=expected_headings[slug]:
                    raise RuntimeError('Rendered text did not match the generated project.')
                shot=page.screenshot(timeout=6500)
                if page.url!=BASE+slug or errors or not {'index.html','site.css',js}<=seen or current_identity()!=expected_identity or not shot.startswith(b'\x89PNG'):
                    raise RuntimeError('Sealed SPA render could not be verified.')
                out.append((slug,*viewport,shot))
        finally:
            with_context.close()
    return tuple(out)
