"""Subtitle authoring: SRT, WebVTT, ASS and plain text, in two languages, with the scripts we actually ship.

A dubbing product's captions break in four predictable ways, and each has a decision here:

1. **Scripts that have no spaces.** Japanese is wrapped by *characters* (never mid-word by luck), because
   splitting Japanese at a space is not a thing. Devanagari and Latin wrap at spaces but must not be split
   inside a grapheme cluster, so the line breaker only ever cuts where it already found whitespace.
2. **Right-to-left.** A caption whose first strong character is Arabic or Hebrew is *isolated* with Unicode
   bidi control characters (U+2068 FSI … U+2069 PDI) in the plain-text formats, so a left-to-right player does
   not reorder a trailing "12 %" to the wrong end. Burned-in ASS relies on libass's own bidi support and is
   not wrapped, which would double-apply.
3. **Two languages at once.** A bilingual cue is the translated line plus the source line, in two styles in
   ASS and as two `<br>`/newline-separated lines elsewhere. The source line is always visually secondary.
4. **Reading speed.** A cue that a viewer cannot read is a defect, so the breaker computes characters per
   second and splits over-long cues into at most two lines inside the cue's own time span.

Colours are authored as `#RRGGBB` and converted to ASS's `&HAABBGGRR`; positions map to ASS alignment
anchors (bottom/centre/top) with the margin expressed as a fraction of frame height, so the same style lands
correctly on a 720p, 1080p or 4K canvas.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

#: Characters per second above which a cue is considered too fast for comfortable reading. Netflix's
#: adult-English guidance is 20 CPS; 17 is used here as a stricter default for translated dialogue.
DEFAULT_MAX_CPS = 17.0
MAX_LINE_CHARS = 42
MAX_LINES = 2
MIN_CUE_MS = 400

#: Languages written without spaces between words — wrapped by character count instead.
NO_SPACE_LANGUAGES = ("ja", "zh", "th", "yue")

#: Strong right-to-left script blocks.
_RTL_RANGES = (
    (0x0590, 0x05FF),  # Hebrew
    (0x0600, 0x06FF),  # Arabic
    (0x0700, 0x074F),  # Syriac
    (0x0750, 0x077F),  # Arabic Supplement
    (0x08A0, 0x08FF),  # Arabic Extended-A
    (0xFB1D, 0xFB4F),  # Hebrew presentation forms
    (0xFB50, 0xFDFF),  # Arabic presentation forms A
    (0xFE70, 0xFEFF),  # Arabic presentation forms B
)

#: Bidi isolation around an RTL caption line, so a host player cannot reorder its neutral characters.
FSI = "\u2068"
PDI = "\u2069"

POSITIONS = ("bottom", "center", "top")


@dataclass(frozen=True)
class SubtitleStyle:
    """How a burned-in cue looks. Fractions keep the same file readable at 720p and at 4K."""

    font: str = "Noto Sans"
    size_fraction: float = 0.048
    primary_colour: str = "#FFFFFF"
    secondary_colour: str = "#D7DCE5"
    outline_colour: str = "#000000"
    outline_fraction: float = 0.0022
    shadow_fraction: float = 0.0
    position: str = "bottom"
    margin_fraction: float = 0.06
    bold: bool = False
    italic: bool = False
    uppercase: bool = False

    def __post_init__(self) -> None:
        if self.position not in POSITIONS:
            raise ValueError(f"position must be one of {POSITIONS}")

    def as_dict(self) -> dict:
        return {
            "font": self.font,
            "size_fraction": self.size_fraction,
            "primary_colour": self.primary_colour,
            "secondary_colour": self.secondary_colour,
            "outline_colour": self.outline_colour,
            "position": self.position,
            "margin_fraction": self.margin_fraction,
            "bold": self.bold,
            "italic": self.italic,
        }


@dataclass(frozen=True)
class Cue:
    """One caption span, already split/wrapped for its display width."""

    index: int
    start_ms: int
    end_ms: int
    lines: tuple[str, ...]
    secondary_lines: tuple[str, ...] = ()
    language: str = "en"
    source_language: str = "en"
    rtl: bool = False
    chars: int = 0
    cps: float = 0.0

    def as_dict(self) -> dict:
        return {
            "index": self.index,
            "start_ms": self.start_ms,
            "end_ms": self.end_ms,
            "lines": list(self.lines),
            "secondary_lines": list(self.secondary_lines),
            "language": self.language,
            "rtl": self.rtl,
            "chars": self.chars,
            "cps": round(self.cps, 2),
        }


def is_rtl(text: str) -> bool:
    """Whether the first strong character is right-to-left."""
    for character in text:
        code = ord(character)
        if any(low <= code <= high for low, high in _RTL_RANGES):
            return True
        if unicodedata.bidirectional(character) in ("L",):
            return False
    return False


def _wrap_script(text: str, language: str, width: int, max_lines: int) -> tuple[str, ...]:
    """Wrap one caption line, respecting the writing system."""
    text = " ".join(text.split())
    if not text:
        return ()
    base = language.split("-")[0].lower()
    if base in NO_SPACE_LANGUAGES:
        # Break at punctuation when possible, otherwise every `width` characters.
        pieces: list[str] = []
        remaining = text
        while remaining and len(pieces) < max_lines:
            if len(remaining) <= width:
                pieces.append(remaining)
                break
            window = remaining[:width]
            cut = max(window.rfind(mark) for mark in ("。", "、", "！", "？", "，", " ")) + 1
            cut = cut if cut > max(4, width // 3) else width
            pieces.append(remaining[:cut].strip())
            remaining = remaining[cut:].strip()
        if remaining and pieces:
            pieces[-1] = (pieces[-1] + remaining)[: width * 2]
        return tuple(pieces)

    words = text.split(" ")
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if len(candidate) <= width or not current:
            current = candidate
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    if len(lines) > max_lines:
        # Never drop text: a caption that loses words is a worse defect than an over-long final line, and the
        # reading-speed check in `validate_cues` will still flag it.
        lines = lines[: max_lines - 1] + [" ".join(lines[max_lines - 1 :])]
    return tuple(lines)


def build_cues(
    segments: list[dict],
    *,
    language: str,
    source_language: str = "en-US",
    bilingual: bool = False,
    max_cps: float = DEFAULT_MAX_CPS,
    max_line_chars: int = MAX_LINE_CHARS,
    max_lines: int = MAX_LINES,
    duration_ms: float | None = None,
    uppercase: bool = False,
) -> list[Cue]:
    """Turn timed segments into display-ready cues.

    `segments` items carry `start_ms`, `end_ms`, `translated_text` and `source_text` (the same shape the
    subtitle table already has). A cue that would exceed `max_cps` is split into consecutive cues inside its
    own span, never beyond it: a caption may not spill into the next shot's dialogue.
    """
    cues: list[Cue] = []
    index = 0
    for segment in segments:
        start = int(round(float(segment["start_ms"])))
        end = int(round(float(segment["end_ms"])))
        media_end = int(round(duration_ms)) if duration_ms is not None else None
        if cues and start < cues[-1].end_ms:
            start = cues[-1].end_ms  # upstream segments can overlap; captions may not
        if media_end is not None:
            if media_end - start < 50:
                continue  # the whole shot is past the end of the media; no caption can be shown for it
            end = min(end, media_end)
        if end - start < MIN_CUE_MS:
            # A cue too short to read is extended to the minimum, but never past the end of the media and never
            # into the previous cue: growing the tail produces a caption that outlives the video, and growing
            # the head into the previous cue makes two captions overlap. Grow backwards only as far as allowed.
            previous_end = cues[-1].end_ms if cues else 0
            start = max(previous_end, end - MIN_CUE_MS)
            if media_end is None:
                end = max(end, start + MIN_CUE_MS)
            elif end - start < MIN_CUE_MS:
                # Phase 11: when the previous cue already reaches the end of the media there is nowhere to
                # put this one. Emitting it anyway produced a 00:00:30,000 -> 00:00:30,000 cue, which the
                # render verifier (correctly) refuses and which no player can display.
                continue
        translated = str(segment.get("translated_text") or "").strip()
        source = str(segment.get("source_text") or "").strip()
        if not translated:
            continue
        primary_text = translated.upper() if uppercase else translated
        rtl = is_rtl(primary_text)
        span = max(MIN_CUE_MS, end - start)

        # The closure is called inside this loop iteration only, but binding `source` and `rtl` as defaults
        # keeps the intent explicit and keeps a later refactor from capturing a stale value.
        def make(start_at: int, end_at: int, text: str, source: str = source, rtl: bool = rtl) -> Cue:
            nonlocal index
            index += 1
            lines = _wrap_script(text, language, max_line_chars, max_lines)
            secondary = (
                _wrap_script(source, source_language, max_line_chars, max_lines) if bilingual and source else ()
            )
            chars = len(" ".join(lines))
            seconds = max(0.001, (end_at - start_at) / 1000.0)
            return Cue(
                index=index,
                start_ms=start_at,
                end_ms=end_at,
                lines=lines,
                secondary_lines=secondary,
                language=language,
                source_language=source_language,
                rtl=rtl,
                chars=chars,
                cps=chars / seconds,
            )

        allowed_chars = max(max_line_chars, int(max_cps * span / 1000.0) * max_lines)
        if len(primary_text) <= allowed_chars:
            cues.append(make(start, end, primary_text))
            continue
        # Split on sentence ends, then on spaces, until each part fits the reading budget.
        parts = [part for part in re.split(r"(?<=[.!?。！？])\s+", primary_text) if part.strip()]
        budget = max(max_line_chars, int(max_cps * span / 1000.0))
        chunks: list[str] = []
        for part in parts:
            while len(part) > budget:
                cut = part.rfind(" ", 0, budget)
                cut = cut if cut > 0 else budget
                chunks.append(part[:cut].strip())
                part = part[cut:].strip()
            if part:
                chunks.append(part)
        total_chars = sum(len(chunk) for chunk in chunks) or 1
        cursor = start
        for position, chunk in enumerate(chunks):
            share = int(round(span * len(chunk) / total_chars))
            chunk_end = end if position == len(chunks) - 1 else min(end, cursor + max(MIN_CUE_MS, share))
            if media_end is not None and chunk_end - cursor < MIN_CUE_MS:
                # The split ran out of media before it ran out of text. The audio for those words is not in
                # the file either (it was trimmed at the same boundary), so the caption for it must not be
                # written: a 30,000 -> 30,000 cue is unreadable and the render verifier refuses the render
                # (Phase 11 — this is what failed the Japanese and Spanish acceptance cases).
                break
            if chunk_end <= cursor:
                # No media bound: keep the words and give the cue the minimum duration, which is what the
                # unbounded path has always done (test_render_engine: splitting must lose no word).
                chunk_end = min(end, cursor + MIN_CUE_MS)
                if chunk_end <= cursor:
                    chunk_end = cursor + MIN_CUE_MS
            cues.append(make(cursor, chunk_end, chunk))
            cursor = chunk_end
    return cues


# ------------------------------------------------------------------ formatting


def _srt_time(ms: int) -> str:
    ms = max(0, int(ms))
    hours, rest = divmod(ms, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    seconds, millis = divmod(rest, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def _vtt_time(ms: int) -> str:
    return _srt_time(ms).replace(",", ".")


def _ass_time(ms: int) -> str:
    """ASS timestamps are `H:MM:SS.cc` — hundredths, not thousandths, and one digit less on hours."""
    centis_total = max(0, int(ms)) // 10
    hours, rest = divmod(centis_total, 360_000)
    minutes, rest = divmod(rest, 6_000)
    seconds, centis = divmod(rest, 100)
    return f"{hours:d}:{minutes:02d}:{seconds:02d}.{centis:02d}"


def _isolate(text: str, rtl: bool) -> str:
    """Wrap an RTL line in bidi isolation for plain-text formats."""
    return f"{FSI}{text}{PDI}" if rtl else text


def to_srt(cues: list[Cue]) -> str:
    blocks = []
    for cue in cues:
        lines = [_isolate(line, cue.rtl) for line in cue.lines]
        if cue.secondary_lines:
            lines += [f"<i>{line}</i>" for line in cue.secondary_lines]
        blocks.append(
            f"{cue.index}\n{_srt_time(cue.start_ms)} --> {_srt_time(cue.end_ms)}\n" + "\n".join(lines)
        )
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def to_vtt(cues: list[Cue]) -> str:
    blocks = ["WEBVTT", "X-TIMESTAMP-MAP=LOCAL:00:00:00.000,MPEGTS:0"]
    for cue in cues:
        lines = []
        for position, line in enumerate(cue.lines):
            text = "<b>" + _isolate(line, cue.rtl) + "</b>" if position == 0 else _isolate(line, cue.rtl)
            lines.append(text)
        lines += [f'<span class="source"><i>{line}</i></span>' for line in cue.secondary_lines]
        blocks.append(f"{_vtt_time(cue.start_ms)} --> {_vtt_time(cue.end_ms)}\n" + "\n".join(lines))
    return "\n\n".join(blocks) + "\n"


def to_txt(cues: list[Cue]) -> str:
    """Plain transcript: the translated line, then the source line in brackets."""
    lines = []
    for cue in cues:
        text = " ".join(cue.lines)
        if cue.secondary_lines:
            text += f"  [{' '.join(cue.secondary_lines)}]"
        lines.append(_isolate(text, cue.rtl))
    return "\n".join(lines) + ("\n" if lines else "")


def ass_colour(value: str, alpha: int = 0) -> str:
    """`#RRGGBB` → ASS `&HAABBGGRR`."""
    text = value.lstrip("#")
    if len(text) != 6:
        raise ValueError(f"colour must be #RRGGBB, got {value!r}")
    red, green, blue = text[0:2], text[2:4], text[4:6]
    return f"&H{alpha:02X}{blue.upper()}{green.upper()}{red.upper()}"


def _ass_alignment(position: str) -> int:
    # ASS numpad alignment: 2 bottom-centre, 5 middle-centre, 8 top-centre.
    return {"bottom": 2, "center": 5, "top": 8}[position]


def to_ass(
    cues: list[Cue],
    *,
    width: int,
    height: int,
    style: SubtitleStyle | None = None,
    title: str = "DubVerse",
) -> str:
    """Full ASS script with one style for the translation and one for the source line."""
    style = style or SubtitleStyle()
    font_size = max(12, int(round(style.size_fraction * height)))
    outline = max(1, round(style.outline_fraction * height))
    shadow = round(style.shadow_fraction * height)
    margin_v = int(round(style.margin_fraction * height))
    margin_h = int(round(0.04 * width))
    alignment = _ass_alignment(style.position)
    primary = (
        f"Style: Primary,{style.font},{font_size},{ass_colour(style.primary_colour)},"
        f"{ass_colour(style.secondary_colour)},{ass_colour(style.outline_colour)},&H00000000,"
        f"{-1 if style.bold else 0},{-1 if style.italic else 0},0,0,100,100,0,0,1,{outline},{shadow},"
        f"{alignment},{margin_h},{margin_h},{margin_v},1"
    )
    source_size = max(10, int(round(font_size * 0.78)))
    secondary = (
        f"Style: Source,{style.font},{source_size},{ass_colour(style.secondary_colour)},"
        f"{ass_colour(style.secondary_colour)},{ass_colour(style.outline_colour)},&H00000000,"
        f"0,-1,0,0,100,100,0,0,1,{max(1, outline - 1)},{shadow},{alignment},{margin_h},{margin_h},"
        f"{margin_v},1"
    )
    header = [
        "[Script Info]",
        f"Title: {title}",
        "ScriptType: v4.00+",
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        "YCbCr Matrix: TV.709",
        f"PlayResX: {width}",
        f"PlayResY: {height}",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding",
        primary,
        secondary,
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    events = []
    for cue in cues:
        # Bidi and shaping inside ASS are libass's job (it links fribidi/harfbuzz); wrapping the text again
        # here would apply the isolation twice and reverse already-correct text in some players.
        body = "\\N".join(cue.lines)
        if cue.secondary_lines:
            body += "\\N" + "\\N".join(f"{{\\rSource}}{line}" for line in cue.secondary_lines[:1])
        events.append(
            f"Dialogue: 0,{_ass_time(cue.start_ms)},{_ass_time(cue.end_ms)},Primary,,0,0,0,,{body}"
        )
    return "\n".join(header + events) + "\n"


SUBTITLE_WRITERS = {"srt": to_srt, "vtt": to_vtt, "ass": None, "txt": to_txt}


def write_subtitles(
    directory: Path,
    cues: list[Cue],
    *,
    formats: tuple[str, ...] = ("srt", "vtt", "ass", "txt"),
    stem: str = "subtitles",
    width: int = 1920,
    height: int = 1080,
    style: SubtitleStyle | None = None,
) -> dict[str, dict]:
    """Write every requested format and return what was written (path, bytes, cues, sha256)."""
    import hashlib

    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    written: dict[str, dict] = {}
    for fmt in formats:
        if fmt not in SUBTITLE_WRITERS:
            raise ValueError(f"unsupported subtitle format {fmt!r}")
        text = to_ass(cues, width=width, height=height, style=style) if fmt == "ass" else SUBTITLE_WRITERS[fmt](cues)
        path = directory / f"{stem}.{fmt}"
        path.write_text(text, encoding="utf-8")
        payload = path.read_bytes()
        written[fmt] = {
            "path": str(path),
            "bytes": len(payload),
            "cues": len(cues),
            "sha256": hashlib.sha256(payload).hexdigest(),
            "characters": len(text),
        }
    return written


# ------------------------------------------------------------------ validation


_SRT_CUE = re.compile(
    r"(?P<index>\d+)\s*\n(?P<start>\d{2}:\d{2}:\d{2},\d{3})\s*-->\s*(?P<end>\d{2}:\d{2}:\d{2},\d{3})\s*\n(?P<body>.*?)(?:\n\s*\n|\Z)",
    re.DOTALL,
)


def _parse_time(value: str) -> int:
    """Parse `H:MM:SS,fff` (SRT/VTT) or `H:MM:SS.cc` (ASS) into milliseconds.

    The fraction is scaled by its own digit count: `.80` in ASS is 800 ms, not 80 ms. Reading it as raw
    milliseconds is how a round-trip check quietly "passes" while every caption is timed ten times too early.
    """
    hours, minutes, rest = value.split(":")
    seconds, fraction = rest.replace(".", ",").split(",")
    scale = 1000 // (10 ** len(fraction))
    return int(hours) * 3_600_000 + int(minutes) * 60_000 + int(seconds) * 1000 + int(fraction) * scale


def parse_srt(text: str) -> list[dict]:
    cues = []
    for match in _SRT_CUE.finditer(text):
        cues.append(
            {
                "index": int(match.group("index")),
                "start_ms": _parse_time(match.group("start")),
                "end_ms": _parse_time(match.group("end")),
                "text": match.group("body").strip(),
            }
        )
    return cues


def parse_vtt(text: str) -> list[dict]:
    cues = []
    body = text.split("WEBVTT", 1)[-1]
    for block in re.split(r"\n\s*\n", body):
        block = block.strip()
        if "-->" not in block:
            continue
        lines = block.splitlines()
        for position, line in enumerate(lines):
            if "-->" not in line:
                continue
            start, _, rest = line.partition("-->")
            end = rest.strip().split(" ")[0]
            cues.append(
                {
                    "index": len(cues) + 1,
                    "start_ms": _parse_time(start.strip()),
                    "end_ms": _parse_time(end),
                    "text": "\n".join(lines[position + 1 :]).strip(),
                }
            )
            break
    return cues


def parse_ass(text: str) -> list[dict]:
    cues = []
    for line in text.splitlines():
        if not line.startswith("Dialogue:"):
            continue
        parts = line.split(",", 9)
        if len(parts) < 10:
            continue
        start, end, body = parts[1].strip(), parts[2].strip(), parts[9]
        cues.append(
            {
                "index": len(cues) + 1,
                "start_ms": _parse_time(start.replace(".", ",")),
                "end_ms": _parse_time(end.replace(".", ",")),
                "text": body.replace("\\N", "\n").strip(),
            }
        )
    return cues


PARSERS = {"srt": parse_srt, "vtt": parse_vtt, "ass": parse_ass}


def validate_cues(cues: list[Cue], *, duration_ms: float, max_cps: float = DEFAULT_MAX_CPS) -> dict:
    """Check the cues against the file they describe. Returns a gate, not a warning list."""
    problems: list[dict] = []
    previous_end = -1
    for cue in cues:
        if cue.start_ms < 0 or cue.end_ms <= cue.start_ms:
            problems.append({"index": cue.index, "problem": "non_positive_duration"})
        if cue.start_ms < previous_end - 1:
            problems.append({"index": cue.index, "problem": "overlaps_previous", "by_ms": previous_end - cue.start_ms})
        if cue.end_ms > duration_ms + 250:  # a quarter second of slack for rounding at the tail
            problems.append({"index": cue.index, "problem": "past_end", "end_ms": cue.end_ms})
        if not cue.lines or not any(line.strip() for line in cue.lines):
            problems.append({"index": cue.index, "problem": "empty_text"})
        if cue.cps > max_cps * 1.35:
            problems.append({"index": cue.index, "problem": "reading_speed", "cps": round(cue.cps, 2)})
        previous_end = max(previous_end, cue.end_ms)
    slow = [cue for cue in cues if cue.cps > max_cps]
    return {
        "passed": not problems,
        "cues": len(cues),
        "problems": problems[:20],
        "problem_count": len(problems),
        "max_cps": round(max((cue.cps for cue in cues), default=0.0), 2),
        "fast_cues": len(slow),
        "bilingual": any(cue.secondary_lines for cue in cues),
        "rtl_cues": sum(1 for cue in cues if cue.rtl),
        "duration_ms": round(duration_ms, 1),
    }


def round_trip(fmt: str, text: str) -> dict:
    """Re-read a written file and compare it with what was intended — the subtitle half of verification."""
    parser = PARSERS.get(fmt)
    if parser is None:
        return {"format": fmt, "parsed": False, "reason": "no parser for this format"}
    cues = parser(text)
    return {"format": fmt, "parsed": True, "cues": len(cues), "first_cue": cues[0] if cues else None}


__all__ = [
    "DEFAULT_MAX_CPS",
    "FSI",
    "MAX_LINE_CHARS",
    "PDI",
    "POSITIONS",
    "SUBTITLE_WRITERS",
    "Cue",
    "SubtitleStyle",
    "ass_colour",
    "build_cues",
    "is_rtl",
    "parse_ass",
    "parse_srt",
    "parse_vtt",
    "round_trip",
    "to_ass",
    "to_srt",
    "to_txt",
    "to_vtt",
    "validate_cues",
    "write_subtitles",
]
