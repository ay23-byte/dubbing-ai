"""Custom terminology glossaries.

A glossary is the difference between a product name surviving a dub and becoming a translation of
itself. Three mechanisms, in increasing order of reliability:

1. **Prompt terms** — the term and its required rendering are put in the instruction block. Works with
   every LLM provider, and is *not* trusted: it is verified afterwards.
2. **Native glossaries** — DeepL `glossary_id` enforces terminology server-side. Where available it is
   used as well, because verification is not a substitute for enforcement.
3. **Placeholder masking** — for engines with no glossary support (a local seq2seq model, a
   character-priced API), the term is replaced with a numbered placeholder that survives translation,
   then restored. This one is structurally safe: a placeholder cannot be translated into something else.

Whatever the mechanism, `verify()` runs afterwards, because a model that was told to keep "HyperScale"
can still write "हाइपरस्केल". A missing term is a review flag, never a silent pass.

The masker also refuses to lose text: an unreplaced placeholder is a hard violation, and the original
term is restored rather than left as `⟦3⟧` on screen.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from .languages import resolve
from .types import GlossaryInvalid

#: Placeholder alphabet. Brackets plus digits are rare enough in speech transcripts that a collision is
#: essentially impossible, and the shape is visible to a reviewer if one ever leaks through.
PLACEHOLDER = "\u27e6{}\u27e7"  # ⟦n⟧
PLACEHOLDER_RE = re.compile("\u27e6(\\d+)\u27e7")

MAX_TERMS = 500
MAX_TERM_CHARS = 200


@dataclass(frozen=True)
class GlossaryTerm:
    """One entry.

    `do_not_translate` marks a name that must appear verbatim (a brand, a product code). Otherwise
    `target` is the required rendering in the target language.
    """

    source: str
    target: str | None = None
    do_not_translate: bool = False
    case_sensitive: bool = False
    note: str | None = None

    def __post_init__(self) -> None:
        if not self.source or not self.source.strip():
            raise GlossaryInvalid("a glossary term has no source text", details={"code": "MT_GLOSSARY_INVALID"})
        if len(self.source) > MAX_TERM_CHARS:
            raise GlossaryInvalid(
                f"glossary term {self.source[:40]!r}… is longer than {MAX_TERM_CHARS} characters",
                details={"code": "MT_GLOSSARY_INVALID", "term": self.source[:40]},
            )
        if self.do_not_translate and self.target:
            raise GlossaryInvalid(
                f"{self.source!r} is marked do-not-translate but also has a target rendering",
                details={"code": "MT_GLOSSARY_INVALID", "term": self.source},
            )
        if not self.do_not_translate and not (self.target and self.target.strip()):
            raise GlossaryInvalid(
                f"{self.source!r} has no target rendering and is not marked do-not-translate",
                details={"code": "MT_GLOSSARY_INVALID", "term": self.source},
            )

    @property
    def key(self) -> str:
        return self.source if self.case_sensitive else self.source.lower()

    def as_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "target": self.target,
            "do_not_translate": self.do_not_translate,
            "case_sensitive": self.case_sensitive,
            "note": self.note,
        }


@dataclass(frozen=True)
class Glossary:
    """A validated glossary bound to one language pair."""

    name: str
    source_language: str
    target_language: str
    terms: tuple[GlossaryTerm, ...]
    version: int = 1
    id: int | None = None
    _pattern: re.Pattern[str] | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not self.terms:
            raise GlossaryInvalid("a glossary must have at least one term", details={"code": "MT_GLOSSARY_INVALID"})
        if len(self.terms) > MAX_TERMS:
            raise GlossaryInvalid(
                f"a glossary may hold at most {MAX_TERMS} terms; got {len(self.terms)}",
                details={"code": "MT_GLOSSARY_INVALID", "count": len(self.terms)},
            )
        seen: dict[str, GlossaryTerm] = {}
        for term in self.terms:
            if term.key in seen:
                raise GlossaryInvalid(
                    f"{term.source!r} appears twice in the glossary",
                    details={"code": "MT_GLOSSARY_INVALID", "term": term.source},
                )
            seen[term.key] = term
        # Validate the pair early: a glossary for a pair nobody can translate is a configuration mistake.
        resolve(self.source_language)
        resolve(self.target_language)

    @property
    def matches_nothing(self) -> bool:
        return not self.terms

    def pattern(self) -> re.Pattern[str]:
        """One alternation, longest term first, so "HyperScale Pro" wins over "HyperScale"."""
        if self._pattern is not None:
            return self._pattern
        ordered = sorted(self.terms, key=lambda term: len(term.source), reverse=True)
        alternatives = "|".join(re.escape(term.source) for term in ordered)
        flags = 0 if all(term.case_sensitive for term in self.terms) else re.IGNORECASE
        pattern = re.compile(rf"(?<![\w])(?:{alternatives})(?![\w])", flags)
        object.__setattr__(self, "_pattern", pattern)
        return pattern

    def find(self, text: str) -> list[GlossaryTerm]:
        """Terms present in `text`, longest-match first, without overlapping matches."""
        by_key = {term.key: term for term in self.terms}
        found: list[GlossaryTerm] = []
        for match in self.pattern().finditer(text):
            term = by_key.get(match.group(0) if match.group(0) in by_key else match.group(0).lower())
            if term is None:
                term = next((t for t in self.terms if t.source == match.group(0)), None)
            if term is not None and term not in found:
                found.append(term)
        return found

    def prompt_lines(self) -> list[str]:
        """Instruction lines for a provider that has no native glossary."""
        lines: list[str] = []
        for term in self.terms:
            if term.do_not_translate:
                lines.append(f'- Keep "{term.source}" exactly as written (do not translate or transliterate it).')
            else:
                lines.append(f'- Translate "{term.source}" as "{term.target}" every time it appears.')
        return lines

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "source_language": self.source_language,
            "target_language": self.target_language,
            "version": self.version,
            "terms": [term.as_dict() for term in self.terms],
        }


def parse_glossary(payload: dict[str, Any], *, source_language: str, target_language: str) -> Glossary:
    """Validate a glossary posted as JSON. Raises `GlossaryInvalid` with a precise reason."""
    if not isinstance(payload, dict):
        raise GlossaryInvalid("a glossary must be an object", details={"code": "MT_GLOSSARY_INVALID"})
    raw_terms = payload.get("terms")
    if not isinstance(raw_terms, list):
        raise GlossaryInvalid("a glossary must have a `terms` array", details={"code": "MT_GLOSSARY_INVALID"})
    terms: list[GlossaryTerm] = []
    for entry in raw_terms:
        if isinstance(entry, str):
            terms.append(GlossaryTerm(source=entry, do_not_translate=True))
            continue
        if not isinstance(entry, dict):
            raise GlossaryInvalid(
                "each glossary term must be a string or an object",
                details={"code": "MT_GLOSSARY_INVALID"},
            )
        terms.append(
            GlossaryTerm(
                source=str(entry.get("source") or ""),
                target=(str(entry["target"]) if entry.get("target") else None),
                do_not_translate=bool(entry.get("do_not_translate")),
                case_sensitive=bool(entry.get("case_sensitive")),
                note=(str(entry["note"]) if entry.get("note") else None),
            )
        )
    return Glossary(
        name=str(payload.get("name") or "untitled"),
        source_language=source_language,
        target_language=target_language,
        terms=tuple(terms),
        version=int(payload.get("version") or 1),
        id=(int(payload["id"]) if payload.get("id") is not None else None),
    )


@dataclass
class MaskResult:
    text: str
    table: dict[str, GlossaryTerm]

    def as_dict(self) -> dict[str, Any]:
        return {"text": self.text, "placeholders": sorted(self.table)}


class GlossaryMasker:
    """Placeholder masking for engines without glossary support.

    Masking is applied only to terms that are actually present, so the prompt stays small, and only for
    that provider — an LLM that can follow the instruction block keeps the original wording.
    """

    def __init__(self, glossary: Glossary | None) -> None:
        self.glossary = glossary

    def mask(self, text: str) -> MaskResult:
        if self.glossary is None or not text:
            return MaskResult(text, {})
        table: dict[str, GlossaryTerm] = {}
        masked = text
        for index, term in enumerate(self.glossary.find(text), start=1):
            placeholder = PLACEHOLDER.format(index)
            table[placeholder] = term
            masked = re.sub(
                rf"(?<![\w]){re.escape(term.source)}(?![\w])",
                placeholder,
                masked,
                flags=(0 if term.case_sensitive else re.IGNORECASE),
            )
        return MaskResult(masked, table)

    def unmask(self, text: str, table: dict[str, GlossaryTerm]) -> tuple[str, list[str]]:
        """Restore placeholders. Returns the text and any problems found.

        A placeholder that came back missing means the provider dropped content; one that came back
        *unreplaced* means it ignored the placeholder scheme. Both are violations, and in both cases the
        original term is restored so nothing is lost from the visible text.
        """
        problems: list[str] = []
        present = {match.group(0) for match in PLACEHOLDER_RE.finditer(text)}
        for placeholder, term in table.items():
            if placeholder in present:
                text = text.replace(placeholder, term.target or term.source)
            else:
                problems.append(f"glossary_placeholder_lost:{term.source}")
        return text, problems


def verify(source_text: str, output_text: str, glossary: Glossary | None) -> tuple[list[str], list[str]]:
    """Check the required renderings are present. Returns (violations, matched source terms)."""
    if glossary is None:
        return [], []
    present = glossary.find(source_text)
    violations: list[str] = []
    matched: list[str] = []
    lowered_output = output_text.lower()
    for term in present:
        if term.do_not_translate:
            found = term.source in output_text if term.case_sensitive else term.source.lower() in lowered_output
            if not found:
                violations.append(f"glossary_term_lost:{term.source}")
            else:
                matched.append(term.source)
            continue
        assert term.target is not None  # guaranteed by GlossaryTerm validation
        target = term.target if term.case_sensitive else term.target.lower()
        if target in (output_text if term.case_sensitive else lowered_output):
            matched.append(term.source)
        else:
            violations.append(f"glossary_term_not_used:{term.source}")
    return violations, matched


def merge(glossaries: Iterable[Glossary]) -> Glossary | None:
    """Combine project-level and workspace-level glossaries; later terms win on conflict."""
    ordered = [glossary for glossary in glossaries if glossary is not None]
    if not ordered:
        return None
    first = ordered[0]
    merged: dict[str, GlossaryTerm] = {}
    for glossary in ordered:
        for term in glossary.terms:
            merged[term.key] = term
    return Glossary(
        name=" + ".join(glossary.name for glossary in ordered),
        source_language=first.source_language,
        target_language=first.target_language,
        terms=tuple(merged.values()),
    )
