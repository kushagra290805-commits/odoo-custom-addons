# -*- coding: utf-8 -*-
"""Phase 50A: Technology-neutral editor property schema for ComponentTree nodes.

``editor_props`` is the bounded declarative property vocabulary that the
future visual editor (manual and AI-targeted) will use to override
presentation on individual ComponentTree nodes.  It is:

  - Technology-neutral: describes *design intent* (spacing token, alignment
    enum, color token), never raw CSS/Tailwind/JSX strings.
  - Bounded: only the categories and token names defined here are valid;
    arbitrary strings are rejected.
  - Serializable: plain JSON-compatible dicts only.
  - Part of the canonical ComponentTree node: ``editor_props`` lives inside
    the node dict, persisted on the ``WebsiteGenerationArtifact``.

Token references point into the existing ThemeEngine design-token scales
(``spacing-*``, ``radius-*``, ``shadow-*``, ``motion-*``) and color palette
keys — no duplication of the token definitions themselves.

The materializer (CodeGenerationEngine) is responsible for resolving these
abstract tokens into the project's actual styling technology.
"""
from typing import Any, Dict, Optional, Set


# ---------------------------------------------------------------------------
# Valid token/enum vocabularies  (sourced from ThemeEngine token scales)
# ---------------------------------------------------------------------------

# Spacing tokens match ThemeEngine _DENSITY_SCALES keys.
VALID_SPACING_TOKENS: Set[str] = {
    'spacing-xs', 'spacing-sm', 'spacing-md', 'spacing-lg',
    'spacing-xl', 'spacing-2xl',
    'none',  # explicit zero
}

# Radius tokens match ThemeEngine _CORNER_SCALES keys.
VALID_RADIUS_TOKENS: Set[str] = {
    'radius-sm', 'radius-md', 'radius-lg', 'none',
}

# Shadow tokens match ThemeEngine _DEPTH_SCALES keys.
VALID_SHADOW_TOKENS: Set[str] = {
    'shadow-sm', 'shadow-md', 'shadow-lg', 'none',
}

# Color references: theme palette keys (ThemeEngine._derive_palette).
VALID_COLOR_REFS: Set[str] = {
    'primary', 'secondary', 'accent', 'background', 'surface',
    'text', 'text-secondary', 'border', 'muted',
}

# Typography scale references: match ThemeEngine typography_scale keys.
VALID_TYPOGRAPHY_TOKENS: Set[str] = {
    'h1', 'h2', 'h3', 'h4', 'body', 'small',
}

# Alignment enums.
VALID_ALIGNMENTS: Set[str] = {'start', 'center', 'end'}

# Width mode enums.
VALID_WIDTH_MODES: Set[str] = {'narrow', 'standard', 'wide', 'full'}

# The supported editor-property categories and their leaf-key validators.
# Each category maps key-name → set of valid values (or None for free-text
# content that must pass content sanitization).
_CATEGORY_SCHEMA: Dict[str, Dict[str, Optional[Set[str]]]] = {
    'layout': {
        'padding': VALID_SPACING_TOKENS,
        'gap': VALID_SPACING_TOKENS,
        'max_width': VALID_WIDTH_MODES,
        'align': VALID_ALIGNMENTS,
    },
    'typography': {
        'heading_size': VALID_TYPOGRAPHY_TOKENS,
        'body_size': VALID_TYPOGRAPHY_TOKENS,
    },
    'appearance': {
        'background': VALID_COLOR_REFS,
        'foreground': VALID_COLOR_REFS,
        'border_radius': VALID_RADIUS_TOKENS,
        'shadow': VALID_SHADOW_TOKENS,
    },
    'content': {
        # Heading/body text overrides — free-text, sanitized.
        'heading': None,
        'body': None,
    },
}


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def validate_editor_props(props: Any) -> Dict[str, Any]:
    """Validate and sanitize an ``editor_props`` dict.

    Returns a cleaned copy containing only valid categories and keys with
    valid token values.  Invalid/unsupported entries are silently dropped
    (deterministic policy: unknown props are ignored, never injected).

    Raises ``ValueError`` for structurally malformed input (non-dict at the
    top level or category level).
    """
    if props is None:
        return {}
    if not isinstance(props, dict):
        raise ValueError(
            f'editor_props must be a dict, got {type(props).__name__}')

    cleaned: Dict[str, Any] = {}
    for category, entries in props.items():
        if category not in _CATEGORY_SCHEMA:
            continue  # unsupported category silently ignored
        schema = _CATEGORY_SCHEMA[category]
        if not isinstance(entries, dict):
            raise ValueError(
                f'editor_props[{category!r}] must be a dict, '
                f'got {type(entries).__name__}')
        cat_clean: Dict[str, Any] = {}
        for key, value in entries.items():
            if key not in schema:
                continue  # unsupported key silently ignored
            valid_set = schema[key]
            if valid_set is not None:
                # Enum/token validation.
                if str(value) not in valid_set:
                    continue  # invalid token value silently ignored
                cat_clean[key] = str(value)
            else:
                # Free-text content: sanitize against injection.
                cat_clean[key] = _sanitize_text(value)
        if cat_clean:
            cleaned[category] = cat_clean
    return cleaned


def _sanitize_text(value: Any) -> str:
    """Sanitize free-text content for safe embedding in generated source.

    Strips characters that could enable JSX/HTML/JS injection.
    """
    text = str(value or '')
    # Strip angle brackets (JSX/HTML tags), backticks (template literals),
    # script-injection vectors, and Odoo-method patterns.
    for dangerous in ('<', '>', '`', '${', 'javascript:', 'onerror=',
                      'onload=', 'onclick=', 'self.env[', 'self.env.'):
        text = text.replace(dangerous, '')
    # Collapse excessive whitespace.
    text = ' '.join(text.split())
    return text[:2000]  # hard length cap


# ---------------------------------------------------------------------------
# Token resolution helpers (used by CodeGenerationEngine materializer)
# ---------------------------------------------------------------------------

def resolve_spacing_token(token: str, theme_tokens: Dict[str, Any]) -> str:
    """Resolve a spacing token name to its CSS value from the theme.

    Returns the theme value if found, or '' for 'none', or the empty string
    if the token is unresolvable (defensive fallback).
    """
    if token == 'none':
        return '0'
    spacing = theme_tokens.get('spacing') or {}
    return str(spacing.get(token, ''))


def resolve_radius_token(token: str, theme_tokens: Dict[str, Any]) -> str:
    if token == 'none':
        return '0'
    radius = theme_tokens.get('radius') or {}
    return str(radius.get(token, ''))


def resolve_shadow_token(token: str, theme_tokens: Dict[str, Any]) -> str:
    if token == 'none':
        return 'none'
    shadow = theme_tokens.get('shadow') or {}
    return str(shadow.get(token, ''))


def resolve_color_ref(ref: str, palette: Dict[str, str]) -> str:
    """Resolve a color reference to the CSS custom-property form."""
    if ref in palette:
        return f'var(--color-{ref}, {palette[ref]})'
    return ''
