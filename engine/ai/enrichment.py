"""
Deterministic content enrichment.

Computes metadata that the model must not be trusted to produce, e.g.
estimated reading time, tags, and provenance. Keeps generated explanations
separate from source facts where relevant.
"""

from __future__ import annotations

import unicodedata
from typing import Any, Dict, List

from .content_types import ContentType


def _estimate_read_minutes(text_length: int) -> int:
    # ~200 words per minute, 5.5 chars/word average heuristic.
    words = max(1, text_length // 6)
    return max(1, round(words / 200))


def _extract_text(content: Dict[str, Any], content_type: str) -> str:
    parts: List[str] = []
    for key in (
        "narrative",
        "article_body",
        "explanation",
        "definition",
        "instructions",
        "thesis",
        "introduction",
        "conclusion",
        "interpretation",
    ):
        val = content.get(key)
        if isinstance(val, str) and val.strip():
            parts.append(val.strip())
    if content_type == "conversation" and isinstance(content.get("dialogue"), list):
        for turn in content["dialogue"]:
            if isinstance(turn, dict) and turn.get("line"):
                parts.append(str(turn["line"]))
    if content_type == "poetry" and isinstance(content.get("lines"), list):
        parts.extend(str(line) for line in content["lines"] if str(line).strip())
    if content_type == "vocabulary":
        if isinstance(content.get("example_sentences"), list):
            parts.extend(str(s) for s in content["example_sentences"] if str(s).strip())
        if not parts and isinstance(content.get("lemma"), str) and content["lemma"].strip():
            parts.append(content["lemma"].strip())
    if content_type == "grammar" and isinstance(content.get("examples"), list):
        for ex in content["examples"]:
            if isinstance(ex, dict):
                sent = ex.get("sentence") or ex.get("target") or ex.get("example") or ex.get("text")
                if isinstance(sent, str) and sent.strip():
                    parts.append(sent.strip())
    if content_type == "academic_essay" and isinstance(content.get("arguments"), list):
        for arg in content["arguments"]:
            if isinstance(arg, dict):
                text = arg.get("point") or arg.get("claim") or arg.get("argument") or arg.get("body")
                if isinstance(text, str) and text.strip():
                    parts.append(text.strip())
    if content_type == "practice" and isinstance(content.get("questions"), list):
        for q in content["questions"]:
            if isinstance(q, dict):
                prompt = q.get("prompt") or q.get("question")
                if isinstance(prompt, str) and prompt.strip():
                    parts.append(prompt.strip())
    return "\n".join(parts)


def enrich(content_type: str, content: Dict[str, Any]) -> Dict[str, Any]:
    """Return a copy of ``content`` enriched with deterministic metadata."""
    enriched = dict(content)

    meta = dict(enriched.get("meta") or {})
    text = _extract_text(content, content_type)
    meta["estimated_read_minutes"] = _estimate_read_minutes(len(text))

    title = str(meta.get("title", "")).strip()
    if title and not meta.get("tags"):
        meta["tags"] = [unicodedata.normalize("NFC", title.lower())]

    if not meta.get("provenance"):
        meta["provenance"] = {
            "source_name": "generated",
            "license_name": "internal",
            "attribution": "Lexilume Editorial",
        }

    enriched["meta"] = meta
    return enriched
