"""Capture a saved React fixture through an in-memory browser origin, never a live iframe."""
import re
from hashlib import sha256
from urllib.parse import urljoin
from .vite_saved_handoff import UnsupportedBuild
from base64 import b64decode, b64encode

BASE='https://saved-preview.invalid/'
ROOTS=frozenset(('index.html','details/index.html','site.css'))
JS_PATH=re.compile(r'assets/[A-Za-z0-9_-]{1,100}\.js')
MAX=900_000

def accept_react_build(members):
    if type(members) is not list or len(members)!=4:
        raise UnsupportedBuild('Expected exactly two pages, CSS, and a single JavaScript bundle.')
    files={}
    js=[]
    for item in members:
        if type(item) is not dict or set(item)!= {'name','type','digest','blob'}:
            raise UnsupportedBuild('Invalid build member.')
        name,kind,digest,b64=(item[k] for k in ('name','type','digest','blob'))
        if (type(name) is not str or name in files or type(digest) is not str
                or not re.fullmatch(r'[0-9a-f]{64}',digest) or type(b64) is not str
                or not 0 < len(b64) <= ((MAX+2)//3)*4):
            raise UnsupportedBuild('Invalid build identity or size.')
        if JS_PATH.fullmatch(name) and kind=='chunk': js.append(name)
        elif name not in ROOTS or kind!='asset': raise UnsupportedBuild('Unexpected build member.')
        try:
            raw=b64decode(b64,validate=True)
            raw.decode('utf-8',errors='strict')
        except (ValueError,UnicodeError):
            raise UnsupportedBuild('Invalid build encoding.') from None
        if (not 0 < len(raw) <= (MAX if kind=='chunk' else 32_768)
                or b64encode(raw).decode('ascii')!=b64 or sha256(raw).hexdigest()!=digest):
            raise UnsupportedBuild('Build content did not match.')
        files[name]=raw
    if len(js)!=1 or not ROOTS <= files.keys():
        raise UnsupportedBuild('Incomplete build.')
    return files

def capture_react(browser, files, expected_identity, current_identity):
    """Only brokered, ephemeral Chrome; no external network or user profile."""
    routes={BASE:('index.html','text/html'),BASE+'details/':('details/index.html','text/html'),
            BASE+'site.css':('site.css','text/css')}
    script_path=next(name for name in files if JS_PATH.fullmatch(name))
    script=BASE+script_path
    routes[script]=(script_path,'text/javascript')
    csp=(f"sandbox allow-scripts; default-src 'none'; script-src {script}; "
         f"style-src {BASE}site.css; connect-src 'none'; frame-src 'none'; object-src 'none'; "
         "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
    captures=[]
    for width,height in ((1280,900),(390,844)):
        ctx=browser.new_context(viewport={'width':width,'height':height},
            accept_downloads=False)
        try:
            denied=[]
            seen=set()
            def route(r):
                req=r.request
                selected=routes.get(req.url)
                if not selected or req.method!='GET':
                    denied.append('Unexpected fetch blocked')
                    r.abort()
                    return
                name,ctype=selected
                seen.add(req.url)
                r.fulfill(status=200,body=files[name],content_type=ctype+'; charset=utf-8',headers={
                    'Content-Security-Policy':csp,'Cache-Control':'no-store',
                    'X-Content-Type-Options':'nosniff','Referrer-Policy':'no-referrer',
                    # Virtual renderer responses only; no network service listens here.
                    'Access-Control-Allow-Origin':'null',
                })
            ctx.route('**/*',route)
            page=ctx.new_page()
            page.on('pageerror',lambda _:denied.append('Page exception'))
            for slug,required in (('',{script}),('details/',set())):
                if current_identity()!=expected_identity: raise RuntimeError('Saved revision changed.')
                seen.clear()
                url=urljoin(BASE,slug)
                page.goto(url,wait_until='load',timeout=5000)
                page.locator('h1').first.wait_for(state='visible',timeout=5000)
                img=page.screenshot(timeout=5000)
                if (page.url!=url or denied or not ({url,BASE+'site.css'}|required)<=seen
                        or not img.startswith(b'\x89PNG\r\n\x1a\n') or len(img)>3_000_000
                        or current_identity()!=expected_identity):
                    raise RuntimeError('Saved render evidence could not be verified.')
                captures.append((slug,width,height,img))
        finally:
            ctx.close()
    return tuple(captures)



