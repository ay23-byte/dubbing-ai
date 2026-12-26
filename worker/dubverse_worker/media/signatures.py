"""Container detection from magic numbers (SEC-011 adjacency, DAT-008).

Why this exists: a `Content-Type` header and a file extension are both attacker-controlled. The only
trustworthy statement about a file is what its first bytes say. This module identifies the containers
we accept, rejects the mismatch cases we can detect cheaply, and refuses everything else with a stable
error code so the API can tell the user which formats are supported.

Accepted (decoders permitting): MP4/MOV/M4A (ISO-BMFF `ftyp`), WebM/MKV (EBML), MP3 (ID3 or frame
sync), WAV (RIFF/WAVE), FLAC (`fLaC`), OGG/Opus (`OggS`).
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path

from ..errors import MediaError

#: Bytes read from the head of the file: enough for every signature below, small enough to be free.
HEAD_BYTES = 64

#: ISO-BMFF brands we treat as MP4/MOV/M4A. `ftyp` must appear within the first 12 bytes.
ISO_BMFF_BRANDS = {
    "isom",
    "iso2",
    "iso4",
    "iso5",
    "iso6",
    "mp41",
    "mp42",
    "avc1",
    "dash",
    "M4V ",
    "M4A ",
    "M4B ",
    "qt  ",  # QuickTime (.mov)
    "3gp4",
    "3gp5",
    "3g2a",
    "mmp4",
    "MSNV",
}

#: MP3 frame sync: 11 bits set. Followed by a valid version/layer combination.
MP3_FRAME_SYNC = b"\xff"


@dataclass(frozen=True)
class ContainerSignature:
    """What the bytes say the file is — independent of its name."""

    container: str
    """Short identifier: `mp4`, `mov`, `webm`, `matroska`, `mp3`, `wav`, `flac`, `ogg`."""

    mime_types: tuple[str, ...]
    """MIME types that are consistent with this container. Used to reject a lying Content-Type."""

    extensions: tuple[str, ...]
    """Extensions we accept for this container (informational; the container always wins)."""

    brand: str | None = None
    """For ISO-BMFF: the `ftyp` brand, which distinguishes `.mov` from `.m4a` from `.mp4`."""

    def as_record(self) -> dict:
        """JSON-safe summary persisted with the asset."""
        return {
            "container": self.container,
            "mime_types": list(self.mime_types),
            "extensions": list(self.extensions),
            "brand": self.brand,
        }


_SIGNATURES: tuple[tuple[bytes, int, str, tuple[str, ...], tuple[str, ...]], ...] = (
    # (magic, offset, container, mime types, extensions)
    (b"RIFF", 0, "wav", ("audio/wav", "audio/x-wav", "audio/wave"), (".wav",)),
    (b"fLaC", 0, "flac", ("audio/flac", "audio/x-flac"), (".flac",)),
    (b"OggS", 0, "ogg", ("audio/ogg", "audio/opus", "video/ogg"), (".ogg", ".opus", ".oga")),
    (b"\x1aE\xdf\xa3", 0, "webm", ("video/webm", "audio/webm"), (".webm",)),
    (b"\x1aE\xdf\xa3", 0, "matroska", ("video/x-matroska", "audio/x-matroska"), (".mkv", ".mka")),
    (b"ID3", 0, "mp3", ("audio/mpeg", "audio/mp3"), (".mp3",)),
    (b"fLaC", 4, "flac", ("audio/flac",), (".flac",)),
)


def _iso_bmff_brand(head: bytes) -> str | None:
    """Return the `ftyp` brand when the head is an ISO-BMFF box sequence."""
    if len(head) < 12 or head[4:8] != b"ftyp":
        return None
    size = struct.unpack(">I", head[0:4])[0]
    if size < 12 or size > 64:
        return None
    brand = head[8:12]
    try:
        return brand.decode("ascii")
    except UnicodeDecodeError:
        return None


def detect_container(path: str | Path, *, head: bytes | None = None) -> ContainerSignature:
    """Identify the container from the first bytes of `path` (or from a supplied `head`)."""
    if head is None:
        with open(path, "rb") as handle:
            head = handle.read(HEAD_BYTES)

    if len(head) < 12:
        raise MediaError(
            "the file is too small to be a media container",
            details={"code": "MEDIA_TOO_SMALL", "bytes": len(head)},
        )

    brand = _iso_bmff_brand(head)
    if brand is not None:
        normalised = brand.strip()
        if brand not in ISO_BMFF_BRANDS:
            raise MediaError(
                f"unsupported ISO-BMFF brand {normalised!r}",
                details={"code": "MEDIA_UNSUPPORTED_BRAND", "brand": normalised},
            )
        container = "mov" if brand == "qt  " else ("m4a" if brand in {"M4A ", "M4B "} else "mp4")
        mimes = ("video/quicktime", "video/mp4") if container == "mov" else ("video/mp4", "audio/mp4", "audio/x-m4a")
        extensions = (".mov",) if container == "mov" else ((".m4a", ".m4b") if container == "m4a" else (".mp4", ".m4v"))
        return ContainerSignature(container=container, mime_types=mimes, extensions=extensions, brand=normalised)

    # EBML: distinguish WebM from Matroska by the DocType string inside the header.
    if head.startswith(b"\x1aE\xdf\xa3"):
        if b"webm" in head:
            return ContainerSignature("webm", ("video/webm", "audio/webm"), (".webm",))
        return ContainerSignature("matroska", ("video/x-matroska", "audio/x-matroska"), (".mkv", ".mka"))

    for magic, offset, container, mimes, extensions in _SIGNATURES:
        if head[offset : offset + len(magic)] == magic:
            if container == "wav" and head[8:12] != b"WAVE":
                raise MediaError(
                    "the file claims to be RIFF but is not a WAVE container",
                    details={"code": "MEDIA_BAD_WAVE_HEADER"},
                )
            return ContainerSignature(container, mimes, extensions)

    # MP3 without an ID3 tag: look for a frame sync with a sane version/layer nibble.
    if len(head) >= 4 and head[0:1] == MP3_FRAME_SYNC and (head[1] & 0xE0) == 0xE0:
        version = (head[1] >> 3) & 0x03
        layer = (head[1] >> 1) & 0x03
        if version != 0x01 and layer != 0x00:
            return ContainerSignature("mp3", ("audio/mpeg", "audio/mp3"), (".mp3",))

    raise MediaError(
        "the file is not a supported audio/video container",
        details={"code": "MEDIA_UNSUPPORTED_CONTAINER", "head_hex": head[:16].hex()},
    )


def verify_signature(
    path: str | Path,
    *,
    declared_mime: str | None = None,
    declared_bytes: int | None = None,
    actual_bytes: int | None = None,
) -> ContainerSignature:
    """Detect the container and reject an obviously lying declaration.

    `declared_bytes` is compared with `actual_bytes` when both are known: a truncated upload is caught
    here rather than surfacing as a decode error mid-transcription.
    """
    signature = detect_container(path)

    if declared_mime:
        # Some clients send `application/octet-stream` for everything; only a *confidently wrong*
        # type is an error.
        base = declared_mime.split(";")[0].strip().lower()
        generic = {"", "application/octet-stream", "binary/octet-stream", "application/binary"}
        if base not in generic and base not in signature.mime_types:
            # `video/mp4` is acceptable for an `m4a` container and vice versa; compare families.
            family = {"mp4", "mov", "m4a"}
            declared_family = "mp4" if base in {"video/mp4", "audio/mp4", "audio/x-m4a"} else None
            if declared_family not in family or signature.container not in family:
                raise MediaError(
                    "the declared content type does not match the file's bytes",
                    details={
                        "code": "MEDIA_MIME_MISMATCH",
                        "declared": base,
                        "detected_container": signature.container,
                    },
                )

    if declared_bytes is not None and actual_bytes is not None and declared_bytes != actual_bytes:
        raise MediaError(
            "the uploaded file is shorter or longer than declared",
            details={
                "code": "MEDIA_SIZE_MISMATCH",
                "declared_bytes": declared_bytes,
                "actual_bytes": actual_bytes,
            },
        )

    return signature
