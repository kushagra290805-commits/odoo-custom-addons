# -*- coding: utf-8 -*-
"""Phase 50A: Deterministic canonical node identity for ComponentTree nodes.

Identity is derived from the logical properties of the node (component_id,
semantic role, page path) — NOT from array position, random UUID, React key,
or runtime DOM order.

The canonical identity is a content-addressed hash that:
  - is deterministic: same logical input → same ID
  - is unique: sibling duplicates receive an occurrence suffix
  - is stable: insertion/reordering of other nodes does not change it
  - survives regeneration when the logical component is unchanged
  - is suitable for future Console selection and AI targeted editing

The ``data-nexora-id`` attribute emitted into generated source is a
projection of this canonical identity; the source of truth remains
the ComponentTree node's ``nexora_id`` field.
"""
import hashlib
import re
from typing import Any, Dict, List, Optional


def _normalize(value: str) -> str:
    """Lowercase, strip, collapse whitespace/separators to single dash."""
    v = str(value or '').lower().strip()
    return re.sub(r'[\s_/\\]+', '-', v).strip('-')


def derive_node_id(
    component_id: str,
    semantic: str = '',
    page_path: str = '/',
    provider: str = '',
    logical_name: str = '',
) -> str:
    """Derive a deterministic base identity for a single ComponentTree node.

    The identity is a short content-addressed hash of the node's logical
    properties.  Two nodes with identical (component_id, semantic, page_path,
    provider) receive the same base ID — disambiguation of siblings is
    handled by ``assign_stable_ids``.

    Returns a 12-character hex string prefixed with 'nx-'.
    """
    parts = [
        _normalize(logical_name or ''),
        _normalize(component_id),
        _normalize(semantic),
        _normalize(page_path),
        _normalize(provider),
    ]
    digest = hashlib.sha256('|'.join(parts).encode('utf-8')).hexdigest()[:12]
    return f'nx-{digest}'


def assign_stable_ids(nodes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Assign deterministic ``nexora_id`` to every node in the list.

    When multiple nodes produce the same base ID (identical logical properties),
    each receives a ``-N`` occurrence suffix (0-indexed) to guarantee uniqueness.

    This function does NOT mutate the input list; it returns a new list of
    node dicts with ``nexora_id`` set.
    """
    # First pass: compute base IDs.
    base_ids: List[str] = []
    for node in nodes:
        if not isinstance(node, dict):
            base_ids.append('nx-invalid')
            continue
        metadata = node.get('metadata') or {}
        base = derive_node_id(
            component_id=str(node.get('component_id') or ''),
            semantic=str(metadata.get('semantic') or ''),
            page_path=str(metadata.get('page_path') or '/'),
            provider=str(node.get('provider') or ''),
            logical_name=str(metadata.get('logical_name') or ''),
        )
        base_ids.append(base)

    # Second pass: disambiguate duplicates, preserving existing nexora_ids.
    seen: Dict[str, int] = {}
    result: List[Dict[str, Any]] = []
    
    # Track reserved IDs to avoid assigning them to new nodes
    reserved_ids = {node.get('nexora_id') for node in nodes if isinstance(node, dict) and node.get('nexora_id')}
    
    for node, base in zip(nodes, base_ids):
        if not isinstance(node, dict):
            result.append(node)
            continue
            
        new_node = dict(node)
        
        # 1. If the node already has a canonical identity, preserve it.
        # This is the smallest canonical identity extension: treating nexora_id
        # as a persistent property of the node itself ensures duplicate sibling
        # stability across reorders and insertions, independent of traversal order.
        if new_node.get('nexora_id'):
            result.append(new_node)
            continue
            
        # 2. Otherwise, assign the next available deterministic suffix.
        count = seen.get(base, 0)
        final_id = base if count == 0 else f'{base}-{count}'
        
        while final_id in reserved_ids or final_id in (r.get('nexora_id') for r in result):
            count += 1
            final_id = f'{base}-{count}'
            
        seen[base] = count + 1
        new_node['nexora_id'] = final_id
        result.append(new_node)

    return result
