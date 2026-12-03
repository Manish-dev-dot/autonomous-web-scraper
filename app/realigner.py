from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from bs4 import Tag
from rapidfuzz import fuzz

from app.config import settings
from app.fingerprinter import (
    ElementFingerprint,
    classify_content_signature,
    extract_ancestor_path,
    extract_non_volatile_attrs,
    extract_raw_value,
    extract_sibling_context,
    fingerprint_element,
)
from app.schemas import FieldType, normalize_and_validate_value

_SKIP_TAGS = {"script", "style", "meta", "link", "noscript", "svg", "path", "head", "html", "body"}
_VALID_CSS_IDENT = re.compile(r"^[a-zA-Z_-][a-zA-Z0-9_-]*$")
_INLINE_TEXT_TAGS = {"span", "p", "strong", "em", "b", "i", "small", "label", "div"}
_HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_CONTAINER_TAGS = {"div", "section", "article", "li", "tr", "aside", "main"}


@dataclass(slots=True)
class RealignResult:
    """Winning healed element, normalized value, synthesized CSS selector, and confidence."""

    element: Tag
    extracted_value: Any
    new_selector: str
    confidence_score: float
    fingerprint: ElementFingerprint


def _longest_common_subsequence_len(seq_a: list[str], seq_b: list[str]) -> int:
    if not seq_a or not seq_b:
        return 0
    dp = [0] * (len(seq_b) + 1)
    for item_a in seq_a:
        prev = 0
        for j, item_b in enumerate(seq_b):
            temp = dp[j + 1]
            if item_a == item_b:
                dp[j + 1] = prev + 1
            else:
                dp[j + 1] = max(dp[j + 1], dp[j])
            prev = temp
    return dp[-1]


def _escape_css_attr(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _tag_similarity(expected: str, candidate: str) -> float:
    if expected == candidate:
        return 1.0
    for group in (_INLINE_TEXT_TAGS, _HEADING_TAGS, _CONTAINER_TAGS):
        if expected in group and candidate in group:
            return 0.65
    return 0.0


def _attribute_similarity(fp: ElementFingerprint, cand_attrs: dict[str, str], cand_classes: list[str]) -> float:
    fp_nv = fp.non_volatile_attrs
    fp_cls = " ".join(fp.class_tokens)
    cand_cls = " ".join(cand_classes)

    class_sim = (
        fuzz.token_sort_ratio(fp_cls, cand_cls) / 100.0
        if fp_cls or cand_cls
        else 0.5
    )

    if fp_nv or cand_attrs:
        if not fp_nv or not cand_attrs:
            nv_sim = 0.0
        else:
            fp_pairs = " ".join(f"{k}={v}" for k, v in fp_nv.items())
            cand_pairs = " ".join(f"{k}={v}" for k, v in cand_attrs.items())
            pair_ratio = fuzz.token_sort_ratio(fp_pairs, cand_pairs) / 100.0

            shared_keys = set(fp_nv) & set(cand_attrs)
            union_keys = set(fp_nv) | set(cand_attrs)
            key_scores = [
                fuzz.ratio(fp_nv[k], cand_attrs[k]) / 100.0
                for k in shared_keys
            ]
            exact_key_sim = sum(key_scores) / len(union_keys) if union_keys else 0.0
            nv_sim = 0.5 * pair_ratio + 0.5 * exact_key_sim

        # Non-volatile attributes carry primary weight when CSS classes are refactored.
        return 0.85 * nv_sim + 0.15 * class_sim

    return class_sim


def _structure_similarity(fp: ElementFingerprint, candidate: Tag) -> float:
    tag_sim = _tag_similarity(fp.tag_name, (candidate.name or "").lower())

    # Compare 3-level stored ancestor path against 6-level candidate ancestors via ordered LCS
    # so inserted wrapper <div> elements do not collapse structural matching.
    cand_ancestors = extract_ancestor_path(candidate, depth=6)
    if fp.ancestor_path:
        lcs = _longest_common_subsequence_len(fp.ancestor_path, cand_ancestors)
        ancestor_sim = lcs / len(fp.ancestor_path)
    else:
        ancestor_sim = 1.0 if not cand_ancestors else 0.5

    cand_siblings = extract_sibling_context(candidate, window=2)
    fp_sibs = fp.sibling_context.get("prev", []) + fp.sibling_context.get("next", [])
    cand_sibs = cand_siblings.get("prev", []) + cand_siblings.get("next", [])
    if not fp_sibs and not cand_sibs:
        sibling_sim = 0.8
    elif not fp_sibs or not cand_sibs:
        # Wrapper divs frequently isolate an element from its former siblings.
        sibling_sim = 0.35
    else:
        sibling_sim = fuzz.token_set_ratio(" ".join(fp_sibs), " ".join(cand_sibs)) / 100.0

    return 0.45 * tag_sim + 0.40 * ancestor_sim + 0.15 * sibling_sim


def _content_similarity(fp: ElementFingerprint, candidate_raw: str | None) -> float:
    fp_sig = fp.content_signature or {}
    cand_sig = classify_content_signature(candidate_raw)

    fp_pattern = fp_sig.get("detected_pattern", "text")
    cand_pattern = cand_sig.get("detected_pattern", "text")

    if fp_pattern == cand_pattern:
        pattern_sim = 1.0
    elif {fp_pattern, cand_pattern} <= {"integer", "float", "price"}:
        pattern_sim = 0.5
    else:
        pattern_sim = 0.0

    fp_len = int(fp_sig.get("text_length", 0))
    cand_len = int(cand_sig.get("text_length", 0))
    if fp_len == 0 and cand_len == 0:
        length_sim = 1.0
    elif fp_sig.get("length_bucket") == cand_sig.get("length_bucket"):
        ratio = min(fp_len, cand_len) / max(fp_len, cand_len, 1)
        length_sim = 0.7 + 0.3 * ratio
    else:
        length_sim = min(fp_len, cand_len) / max(fp_len, cand_len, 1)

    digits_match = 1.0 if fp_sig.get("has_digits") == cand_sig.get("has_digits") else 0.0
    currency_match = 1.0 if fp_sig.get("has_currency") == cand_sig.get("has_currency") else 0.0
    flags_sim = 0.5 * digits_match + 0.5 * currency_match

    return 0.55 * pattern_sim + 0.25 * length_sim + 0.20 * flags_sim


def score_candidate(
    target_fp: ElementFingerprint,
    candidate_el: Tag,
    candidate_raw: str | None,
) -> float:
    """Compute weighted similarity score in [0.0, 1.0] between a stored fingerprint and a DOM node."""
    cand_attrs = extract_non_volatile_attrs(candidate_el)
    raw_classes = candidate_el.get("class") or []
    cand_classes = (
        [c.strip() for c in raw_classes.split() if c.strip()]
        if isinstance(raw_classes, str)
        else [str(c).strip() for c in raw_classes if str(c).strip()]
    )

    attr_score = _attribute_similarity(target_fp, cand_attrs, cand_classes)
    struct_score = _structure_similarity(target_fp, candidate_el)
    content_score = _content_similarity(target_fp, candidate_raw)

    total = 0.35 * attr_score + 0.35 * struct_score + 0.30 * content_score
    return round(min(max(total, 0.0), 1.0), 4)


def _nth_of_type_segment(el: Tag) -> str:
    tag = (el.name or "*").lower()
    parent = el.parent
    if not isinstance(parent, Tag):
        return tag
    same_tag_siblings = [
        sib for sib in parent.children
        if isinstance(sib, Tag) and (sib.name or "").lower() == tag
    ]
    if len(same_tag_siblings) <= 1:
        return tag
    index = next((i + 1 for i, sib in enumerate(same_tag_siblings) if sib is el), 1)
    return f"{tag}:nth-of-type({index})"


def synthesize_selector(element: Tag, root: Tag, allow_multiple: bool = False) -> str:
    """Synthesize a clean, resilient CSS selector that locates `element` within `root`."""
    tag = (element.name or "*").lower()
    nv_attrs = extract_non_volatile_attrs(element)

    # 1. Try non-volatile attribute selectors first (e.g., data-testid, itemprop, role).
    preferred_keys = sorted(
        nv_attrs.keys(),
        key=lambda k: (0 if k.startswith("data-test") else 1 if k.startswith("data-") else 2 if k == "itemprop" else 3, k),
    )
    for key in preferred_keys:
        val = nv_attrs[key]
        if not val:
            continue
        candidate_sel = f'{tag}[{key}="{_escape_css_attr(val)}"]'
        matches = root.select(candidate_sel)
        if allow_multiple and matches and element in matches:
            return candidate_sel
        if not allow_multiple and len(matches) == 1 and matches[0] is element:
            return candidate_sel

    # 2. Try valid CSS class selectors on the element.
    raw_classes = element.get("class") or []
    classes = [
        str(c).strip()
        for c in (raw_classes.split() if isinstance(raw_classes, str) else raw_classes)
        if _VALID_CSS_IDENT.match(str(c).strip())
    ]
    if classes:
        for cls_combo in ([classes[0]], classes[:2]):
            candidate_sel = f"{tag}." + ".".join(cls_combo)
            matches = root.select(candidate_sel)
            if allow_multiple and matches and element in matches:
                return candidate_sel
            if not allow_multiple and len(matches) == 1 and matches[0] is element:
                return candidate_sel

    # 3. Combine non-volatile attribute + class if available.
    if preferred_keys and classes:
        k = preferred_keys[0]
        candidate_sel = f'{tag}.{classes[0]}[{k}="{_escape_css_attr(nv_attrs[k])}"]'
        matches = root.select(candidate_sel)
        if matches and (allow_multiple or (len(matches) == 1 and matches[0] is element)):
            return candidate_sel

    # 4. Walk upward from element toward root building a minimal unique CSS path.
    segments: list[str] = []
    curr: Tag | None = element
    while isinstance(curr, Tag) and curr is not root and curr.name not in {"[document]", None}:
        curr_classes = [
            str(c).strip()
            for c in (curr.get("class") or [])
            if _VALID_CSS_IDENT.match(str(c).strip())
        ]
        curr_nv = extract_non_volatile_attrs(curr)
        if curr_nv:
            first_k = next(iter(curr_nv))
            seg = f'{curr.name.lower()}[{first_k}="{_escape_css_attr(curr_nv[first_k])}"]'
        elif curr_classes and curr is element and allow_multiple:
            seg = f"{curr.name.lower()}.{curr_classes[0]}"
        else:
            seg = _nth_of_type_segment(curr) if not allow_multiple or curr is not element else curr.name.lower()

        segments.append(seg)
        candidate_sel = " > ".join(reversed(segments))
        matches = root.select(candidate_sel)
        if allow_multiple and matches and element in matches:
            # Prefer a path with at least one class or semantic attribute when generalizing containers.
            if curr_classes or curr_nv or len(segments) >= 2:
                return candidate_sel
        elif not allow_multiple and len(matches) == 1 and matches[0] is element:
            return candidate_sel

        curr = curr.parent if isinstance(curr.parent, Tag) else None

    return " > ".join(reversed(segments)) if segments else tag


class StructureRealigner:
    """Scans DOM candidates and heals broken selectors using weighted structural + content similarity."""

    def __init__(self, confidence_threshold: float | None = None) -> None:
        self.confidence_threshold = (
            confidence_threshold
            if confidence_threshold is not None
            else settings.realign_confidence_threshold
        )

    def find_best_match(
        self,
        scope: Tag,
        target_fp: ElementFingerprint,
        field_type: FieldType | None = None,
        attribute: str | None = None,
        threshold: float | None = None,
        allow_multiple: bool = False,
    ) -> RealignResult | None:
        """Scan candidate elements in `scope` and return the highest-scoring match above threshold."""
        active_threshold = self.confidence_threshold if threshold is None else threshold
        best_score = 0.0
        best_el: Tag | None = None
        best_val: Any = None

        for candidate in scope.find_all(True):
            if candidate is scope:
                continue
            tag_name = (candidate.name or "").lower()
            if tag_name in _SKIP_TAGS:
                continue

            raw_val = extract_raw_value(candidate, attribute=attribute)
            if field_type is not None:
                is_valid, normalized = normalize_and_validate_value(raw_val, field_type)
                if not is_valid:
                    continue
            else:
                if not raw_val:
                    continue
                normalized = raw_val

            score = score_candidate(target_fp, candidate, raw_val)
            if score > best_score:
                best_score = score
                best_el = candidate
                best_val = normalized

        if best_el is None or best_score < active_threshold:
            return None

        new_selector = synthesize_selector(best_el, scope, allow_multiple=allow_multiple)
        new_fp = fingerprint_element(best_el, attribute=attribute)
        return RealignResult(
            element=best_el,
            extracted_value=best_val,
            new_selector=new_selector,
            confidence_score=best_score,
            fingerprint=new_fp,
        )
