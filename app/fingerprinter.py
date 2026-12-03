from __future__ import annotations

import re
from typing import Any

from bs4 import Tag
from pydantic import BaseModel, Field

_NON_VOLATILE_EXACT = {"role", "itemprop", "name", "type", "rel", "for", "property"}
_NON_VOLATILE_PREFIXES = ("data-", "aria-")

_PRICE_PATTERN = re.compile(
    r"^\s*(?:[$€£¥₹]|USD|EUR|GBP)?\s*[-+]?\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?\s*(?:USD|EUR|GBP)?\s*$",
    re.IGNORECASE,
)
_CURRENCY_MARKER = re.compile(r"([$€£¥₹]|USD|EUR|GBP|\.\d{2}\b)", re.IGNORECASE)
_INT_PATTERN = re.compile(r"^\s*[-+]?\d[\d,]*\s*$")
_FLOAT_PATTERN = re.compile(r"^\s*[-+]?\d[\d,]*\.\d+\s*$")
_DATE_PATTERN = re.compile(
    r"^(?:\d{4}[-/]\d{2}[-/]\d{2}|\d{2}[-/]\d{2}[-/]\d{4}|[A-Za-z]{3,9}\s+\d{1,2},\s+\d{4})$"
)
_URL_PATTERN = re.compile(r"^(?:https?://\S+|/\S*)$", re.IGNORECASE)
_EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class ElementFingerprint(BaseModel):
    """Structural and content signature captured from a matched DOM element."""

    tag_name: str
    class_tokens: list[str] = Field(default_factory=list)
    non_volatile_attrs: dict[str, str] = Field(default_factory=dict)
    ancestor_path: list[str] = Field(default_factory=list)
    sibling_context: dict[str, list[str]] = Field(default_factory=lambda: {"prev": [], "next": []})
    content_signature: dict[str, Any] = Field(default_factory=dict)


def extract_raw_value(element: Tag, attribute: str | None = None) -> str | None:
    """Extract raw string content or attribute value from a BeautifulSoup Tag."""
    if attribute:
        attr_val = element.get(attribute)
        if attr_val is None:
            return None
        if isinstance(attr_val, list):
            return " ".join(str(item) for item in attr_val).strip()
        return str(attr_val).strip()
    text = element.get_text(" ", strip=True)
    return text if text else None


def extract_non_volatile_attrs(element: Tag) -> dict[str, str]:
    """Extract stable semantic attributes such as data-*, role, aria-*, and itemprop."""
    result: dict[str, str] = {}
    for key, value in element.attrs.items():
        lower_key = key.lower()
        if lower_key in _NON_VOLATILE_EXACT or lower_key.startswith(_NON_VOLATILE_PREFIXES):
            if isinstance(value, list):
                result[lower_key] = " ".join(str(v) for v in value).strip()
            else:
                result[lower_key] = str(value).strip()
    return dict(sorted(result.items()))


def extract_ancestor_path(element: Tag, depth: int = 3) -> list[str]:
    """Return up to `depth` ancestor tag names starting from the immediate parent."""
    ancestors: list[str] = []
    parent = element.parent
    while isinstance(parent, Tag) and parent.name not in {"[document]", None} and len(ancestors) < depth:
        ancestors.append(parent.name.lower())
        parent = parent.parent
    return ancestors


def extract_sibling_context(element: Tag, window: int = 2) -> dict[str, list[str]]:
    """Return tag names of adjacent previous and next sibling elements."""
    prev_tags: list[str] = []
    curr = element.previous_sibling
    while curr is not None and len(prev_tags) < window:
        if isinstance(curr, Tag) and curr.name:
            prev_tags.append(curr.name.lower())
        curr = curr.previous_sibling

    next_tags: list[str] = []
    curr = element.next_sibling
    while curr is not None and len(next_tags) < window:
        if isinstance(curr, Tag) and curr.name:
            next_tags.append(curr.name.lower())
        curr = curr.next_sibling

    return {"prev": list(reversed(prev_tags)), "next": next_tags}


def classify_content_signature(raw_value: str | None) -> dict[str, Any]:
    """Compute a content-type and length signature for an element's extracted value."""
    text = " ".join((raw_value or "").split())
    length = len(text)

    if length == 0:
        detected = "empty"
    elif _URL_PATTERN.match(text):
        detected = "url"
    elif _EMAIL_PATTERN.match(text):
        detected = "email"
    elif _DATE_PATTERN.match(text):
        detected = "date"
    elif _PRICE_PATTERN.match(text) and _CURRENCY_MARKER.search(text):
        detected = "price"
    elif _INT_PATTERN.match(text):
        detected = "integer"
    elif _FLOAT_PATTERN.match(text):
        detected = "float"
    else:
        detected = "text"

    if length <= 15:
        length_bucket = "short"
    elif length <= 80:
        length_bucket = "medium"
    else:
        length_bucket = "long"

    return {
        "detected_pattern": detected,
        "text_length": length,
        "length_bucket": length_bucket,
        "has_digits": any(ch.isdigit() for ch in text),
        "has_currency": bool(_CURRENCY_MARKER.search(text)),
        "word_count": len(text.split()) if text else 0,
        "sample_text": text[:80],
    }


def fingerprint_element(element: Tag, attribute: str | None = None) -> ElementFingerprint:
    """Build a complete structural and content fingerprint for a DOM element."""
    raw_classes = element.get("class") or []
    if isinstance(raw_classes, str):
        class_tokens = [c.strip() for c in raw_classes.split() if c.strip()]
    else:
        class_tokens = [str(c).strip() for c in raw_classes if str(c).strip()]

    raw_val = extract_raw_value(element, attribute=attribute)
    return ElementFingerprint(
        tag_name=(element.name or "").lower(),
        class_tokens=class_tokens,
        non_volatile_attrs=extract_non_volatile_attrs(element),
        ancestor_path=extract_ancestor_path(element, depth=3),
        sibling_context=extract_sibling_context(element, window=2),
        content_signature=classify_content_signature(raw_val),
    )
