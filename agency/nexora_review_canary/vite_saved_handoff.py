"""Admit final in-memory output from a trusted static build owner, not workspace paths."""
from base64 import b64decode, b64encode
from hashlib import sha256
from hmac import compare_digest

PATHS=frozenset(('index.html','details/index.html','site.css'))
MAX_FILE=16_384

class UnsupportedBuild(ValueError):
    pass

def accept_static_build(members):
    if type(members) is not list or len(members)!=len(PATHS):
        raise UnsupportedBuild('Build is not a supported two-page static export.')
    files={}
    for item in members:
        if type(item) is not dict or set(item)!= {'name','type','digest','blob'}:
            raise UnsupportedBuild('Invalid build member evidence.')
        path,kind,digest,encoded=(item[key] for key in ('name','type','digest','blob'))
        if (type(path) is not str or path not in PATHS or path in files or kind!='asset'
                or type(digest) is not str or len(digest)!=64 or not digest.isascii()
                or type(encoded) is not str or not 0 < len(encoded) <= ((MAX_FILE+2)//3)*4):
            raise UnsupportedBuild('Unsupported output file or digest.')
        try:
            raw=b64decode(encoded,validate=True)
            raw.decode('utf-8',errors='strict')
        except (ValueError,UnicodeError):
            raise UnsupportedBuild('Invalid output bytes.') from None
        if (not 0 < len(raw) <= MAX_FILE or b64encode(raw).decode('ascii')!=encoded
                or not compare_digest(sha256(raw).hexdigest(),digest)):
            raise UnsupportedBuild('Build output changed or failed bounds.')
        files[path]=raw
    return files

