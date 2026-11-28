"""Bounded diagnostics and canonical render identity; no response storage."""
import hashlib
import json
import re
from dataclasses import asdict
from pathlib import Path

# Controlled actions cannot echo submitted personal data or provider secrets.
ACTIONS = {
 'separate_demonstration_reviews':'Render supplied reviews separately with individual demonstration labels; omit fallback experiences.',
 'individual_synthetic_profiles':'Render each requested fictional profile with its own provenance label.',
 'rendered_service_pairing':'Keep each service description attached to its corresponding title.',
 'customer_copy_internal_instructions':'Remove implementation instructions from customer copy.',
 'faq_context':'Use questions and answers about the requested business and page.',
 'pricing_semantics':'Use supplied amounts only; omit unsupported recurring periods.',
 'consent':'Require unchecked-by-default contact consent before submission.',
 'artwork':'Use relevant artwork and keep its labels visible.',
 'layout':'Correct observed spacing, clipping or overflow in the target.',
 'navigation':'Make the requested route and navigation control work.',
 'runtime':'Resolve the observed runtime failure before acceptance.',
 'rendered_artifact_matches_canonical':'Render and inspect the current canonical artifact before reviewing it.',
 'desktop_no_horizontal_overflow':'Remove horizontal overflow at the desktop viewport.',
 'mobile_no_horizontal_overflow':'Remove horizontal overflow at the required mobile viewport.',
 'visible_loaded_artwork':'Ensure the requested artwork loads and has visible dimensions.',
 'mobile_visible_artwork':'Ensure artwork remains visible at the mobile viewport.',
 'bounded_hero_spacing':'Reduce excessive Hero padding in the target layout.',
 'other':'Check the target against the original requirement and correct the observed discrepancy.',
}
SECTIONS={'Hero','Content','Testimonial','ServicesGrid','Pricing','FAQ','ContactForm','navigation','page'}
RESULTS={'passed','failed','missing','mismatched','unverified'}

def structured_findings(values, pages=None):
    if not isinstance(values,list) or len(values)>20:
        raise ValueError('Findings exceed bounded structured contract')
    out=[]
    for item in values:
        if not isinstance(item,dict) or set(item)-{'requirement_code','page','section','correction','observed_result'}:
            raise ValueError('Invalid structured finding')
        code=item.get('requirement_code');page=item.get('page','');section=item.get('section','page')
        correction=item.get('correction','');observed=item.get('observed_result','unverified')
        if not isinstance(code,str) or code not in ACTIONS or not isinstance(page,str) or len(page)>80 or (page and (not re.fullmatch(r'/[a-zA-Z0-9/_-]*',page) or (pages is not None and page not in pages))):
            raise ValueError('Invalid requirement or target')
        if not isinstance(section,str) or section not in SECTIONS or not isinstance(observed,str) or observed not in RESULTS or not isinstance(correction,str) or len(correction)>240:
            raise ValueError('Invalid correction or observation')
        out.append({'requirement_code':code,'page':page,'section':section,
                    'correction':ACTIONS[code],'observed_result':observed})
    return out

def artifact_identity(artifact):
    data={key:asdict(getattr(artifact,key)) for key in ('content','assets','theme','architecture','component_tree')}
    return hashlib.sha256(json.dumps(data,sort_keys=True,default=str,separators=(',',':')).encode()).hexdigest()

def deterministic_findings(artifact):
    findings=[]
    for issue in artifact.validation.issues:
        if issue.get('type')!='error':continue
        code=issue.get('code') if issue.get('code') in ACTIONS else 'runtime'
        page=issue.get('path','')
        if page not in artifact.content.pages:page=''
        findings.append({'requirement_code':code,'page':page,'section':'page','correction':'','observed_result':'failed'})
        if len(findings)==20:break
    return structured_findings(findings,artifact.content.pages)

def rendered_files_identity(root):
    root=Path(root);manifest=[]
    for directory in ('src','public'):
        for p in sorted((root/directory).rglob('*')):
            if p.is_file():
                manifest.append((p.relative_to(root).as_posix(),hashlib.sha256(p.read_bytes()).hexdigest()))
    return hashlib.sha256(json.dumps(manifest,separators=(',',':')).encode()).hexdigest()
