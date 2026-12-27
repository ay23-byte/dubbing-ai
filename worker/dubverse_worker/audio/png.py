"""A minimal PNG writer, so the evaluation can attach waveforms without Pillow or matplotlib.

Why hand-rolled: the worker image has no imaging library and adding one for a report artefact would be a
dependency, a licence review and ~40 MB of wheel for something the PNG spec makes easy — zlib is in the
standard library. `write_waveform_png` draws a min/max envelope per pixel column (the standard way a
waveform is rendered) plus a centre line and grid ticks, so a reviewer can see clipping, drift and level at
a glance.
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

import numpy as np

BACKGROUND = (16, 18, 22)
GRID = (46, 52, 62)
CENTRE = (70, 78, 92)
TRACE_LEFT = (64, 190, 255)
TRACE_RIGHT = (255, 150, 74)
TRACE_MONO = (150, 220, 160)


class _Canvas:
    def __init__(self, width: int, height: int, colour: tuple[int, int, int]) -> None:
        self.width = width
        self.height = height
        self.pixels = np.zeros((height, width, 3), dtype=np.uint8)
        self.pixels[:, :] = colour

    def line(self, x: int, y0: int, y1: int, colour: tuple[int, int, int]) -> None:
        if not 0 <= x < self.width:
            return
        top, bottom = sorted((max(0, min(self.height - 1, y0)), max(0, min(self.height - 1, y1))))
        self.pixels[top : bottom + 1, x] = colour

    def row(self, y: int, colour: tuple[int, int, int]) -> None:
        if 0 <= y < self.height:
            self.pixels[y, :] = colour

    def column(self, x: int, colour: tuple[int, int, int]) -> None:
        if 0 <= x < self.width:
            self.pixels[:, x] = colour

    def encode(self) -> bytes:
        raw = b"".join(
            b"\x00" + self.pixels[y].tobytes() for y in range(self.height)
        )

        def chunk(kind: bytes, payload: bytes) -> bytes:
            return (
                struct.pack(">I", len(payload))
                + kind
                + payload
                + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)
            )

        header = struct.pack(">IIBBBBB", self.width, self.height, 8, 2, 0, 0, 0)
        payload = zlib.compress(raw, 6)
        return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", payload) + chunk(b"IEND", b"")


def write_waveform_png(
    path: str | Path,
    samples: np.ndarray,
    sample_rate: int,
    *,
    width: int = 1200,
    height: int = 260,
    title_marks: int = 10,
    regions: list[tuple[float, float]] | None = None,
) -> dict:
    """Render a min/max envelope waveform. Stereo is drawn as two halves, mono as one centred trace.

    `regions` are (start_ms, end_ms) spans to shade — used to show where the dub's speech sits over a bed.
    Returns a small dict describing the image, which the report embeds so the artefact is machine-checkable
    and not just a picture.
    """
    data = np.asarray(samples, dtype=np.float64)
    channels = [data] if data.ndim == 1 else ([data[0], data[1]] if data.shape[0] == 2 else [data[:, 0], data[:, 1]])
    total = channels[0].size
    canvas = _Canvas(width, height, BACKGROUND)
    for tick in range(1, title_marks):
        canvas.column(int(width * tick / title_marks), GRID)
    half = height // 2
    canvas.row(half, CENTRE)

    def draw(channel: np.ndarray, colour: tuple[int, int, int], top: int, bottom: int) -> None:
        span = bottom - top
        centre = top + span // 2
        canvas.row(centre, CENTRE)
        per_column = max(1, total // width)
        for column_index in range(width):
            start = column_index * per_column
            stop = min(total, start + per_column)
            if stop <= start:
                break
            window = channel[start:stop]
            low, high = float(np.min(window)), float(np.max(window))
            y_high = centre - int(round(np.clip(high, -1, 1) * span / 2))
            y_low = centre - int(round(np.clip(low, -1, 1) * span / 2))
            canvas.line(column_index, y_low, y_high, colour)

    if len(channels) == 2:
        draw(channels[0], TRACE_LEFT, 0, half)
        draw(channels[1], TRACE_RIGHT, half, height)
    else:
        draw(channels[0], TRACE_MONO, 0, height)

    if regions:
        for start_ms, end_ms in regions:
            x0 = int(width * start_ms / max(1e-9, total * 1000.0 / sample_rate))
            x1 = int(width * end_ms / max(1e-9, total * 1000.0 / sample_rate))
            for x in range(max(0, x0), min(width, x1), 4):
                for y in range(0, 3):
                    canvas.line(x, y, y, GRID)

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(canvas.encode())
    peak = float(np.max(np.abs(data))) if data.size else 0.0
    return {
        "path": str(target),
        "width": width,
        "height": height,
        "duration_ms": round(total * 1000.0 / sample_rate, 1),
        "peak": round(peak, 4),
        "bytes": target.stat().st_size,
        "regions": len(regions or []),
    }


__all__ = ["write_waveform_png"]
