"""Authorised fixtures for the Phase 11 acceptance matrix.

Every source is either a public-domain recording already vendored in this repository or audio this
repository rendered itself with a licensed model. Nothing is downloaded and nothing is synthesised to
*look* like speech: the durations that the matrix asks for are reached by tiling real speech with
deterministic silence, and the construction is recorded in the case metadata with a digest.

The tiling is honest but it is a limitation, and the report says so: a 30-minute cell built from a
15-second excerpt measures the pipeline's behaviour on long timelines, not its behaviour on 30 minutes
of varied speech.
"""

from __future__ import annotations

import hashlib
import json
import wave
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import numpy as np

from ..media.extract import write_wav

REPO_ROOT = Path(__file__).resolve().parents[3]


@cache
def _transcript(entry: str | Path) -> str:
    """The transcript for one recording: literal text, or the vendored transcript file."""
    if isinstance(entry, Path):
        if not entry.exists():
            raise FileNotFoundError(
                f"the transcript {entry} is part of the Phase 11 test fixtures and is not shipped in the "
                "production image; pass the text with the dataset instead of importing it from here"
            )
        return entry.read_text(encoding="utf-8").strip()
    return entry

AUDIO_DIR = REPO_ROOT / "worker" / "tests" / "fixtures" / "audio"
PHASE05_AUDIO = REPO_ROOT / "docs" / "phase05" / "audio"


@dataclass(frozen=True)
class Source:
    """One authorised recording, with the text that is actually spoken in it.

    `transcripts` holds either the text itself or the file it lives in, and `scripts` reads it on demand. That
    indirection is not cosmetic: this module is imported by the cross-language runner *inside the production
    image*, which ships the worker package but not the Phase 11 test fixtures, and reading those transcripts at
    import time made the whole QA package unimportable there — the run died before it could report a direction.
    """

    id: str
    language: str
    files: tuple[Path, ...]
    transcripts: tuple[str | Path, ...]
    licence: str
    conditions: tuple[str, ...]

    @property
    def scripts(self) -> tuple[str, ...]:
        """What is spoken in each file, read when it is asked for."""
        return tuple(_transcript(entry) for entry in self.transcripts)


SOURCES: dict[str, Source] = {
    "en-US": Source(
        id="librivox-austen",
        language="en-US",
        files=(AUDIO_DIR / "librivox-austen-0880.wav", AUDIO_DIR / "librivox-austen-0920.wav"),
        transcripts=(
            AUDIO_DIR / "librivox-austen-0880.txt",
            AUDIO_DIR / "librivox-austen-0920.txt",
        ),
        licence="LibriVox recording of a public-domain text (Sense and Sensibility, 1811), vendored by cmusphinx",
        conditions=("clean", "single-speaker", "16 kHz mono"),
    ),
    "hi": Source(
        id="kokoro-hi",
        language="hi",
        files=(PHASE05_AUDIO / "hi.wav",),
        transcripts=(
            "सुप्रभात, मैं ऑरोरा सपोर्ट से प्रिया बोल रही हूँ। आपका ऑर्डर 48213 बारह मार्च को भेज दिया गया था। "
            "धन्यवाद। कृपया रसीद ईमेल पर भेज दीजिए।",
        ),
        licence="Kokoro-82M (Apache-2.0) output rendered by this repository in Phase 05",
        conditions=("clean", "single-speaker", "24 kHz mono"),
    ),
    "hi-Latn": Source(
        id="kokoro-hinglish",
        language="hi-Latn",
        files=(PHASE05_AUDIO / "hi-Latn.wav",),
        transcripts=(
            "Namaste, main Aurora Support se Priya bol rahi hoon. Aapka order 48213 kal subah deliver ho "
            "jayega. Dhanyavaad, receipt email par bhej dijiye.",
        ),
        licence="Kokoro-82M (Apache-2.0) output rendered by this repository in Phase 05",
        conditions=("clean", "single-speaker", "24 kHz mono", "code-mixed Latin script"),
    ),
    "ja": Source(
        id="kokoro-ja",
        language="ja",
        files=(PHASE05_AUDIO / "ja.wav",),
        transcripts=(
            "おはようございます。オーロラサポートのプリヤです。ご注文番号48213は三月十二日に発送しました。"
            "ありがとうございます。領収書をメールでお願いします。",
        ),
        licence="Kokoro-82M (Apache-2.0) output rendered by this repository in Phase 05",
        conditions=("clean", "single-speaker", "24 kHz mono"),
    ),
    "es": Source(
        id="kokoro-es",
        language="es",
        files=(PHASE05_AUDIO / "es.wav",),
        transcripts=(
            "Buenos días, le llamo de Atención al Cliente de Aurora. Su pedido 48213 se envió el doce de "
            "marzo. Gracias. Por favor, envíe el recibo por correo electrónico.",
        ),
        licence="Kokoro-82M (Apache-2.0) output rendered by this repository in Phase 05",
        conditions=("clean", "single-speaker", "24 kHz mono"),
    ),
}

#: The text actually spoken in `docs/phase05/audio/en-US.wav` (see `tts/evaluate.py` SCRIPTS).
PHASE05_EN_SCRIPT = (
    "Good morning, this is Priya calling from Aurora Support. "
    "Your order 48213 was shipped on 12 March and arrives on Tuesday. "
    "Thank you. Please send the receipt to priya@example.com."
)

#: The second authorised human recording, used for the multi-speaker condition: a different reader with a
#: different voice, public domain (US Government, 1961).
SECOND_SPEAKER = AUDIO_DIR / "jfk-inaugural.flac"

#: Educational script for the "educational" condition. It carries numbers and proper nouns on purpose:
#: the matrix measures whether a dub keeps them, and a script without them cannot be measured.
EDUCATIONAL_SCRIPT = (
    "Lesson three. Mars completes one orbit every 687 Earth days. "
    "The Voyager two probe launched in 1977 and still transmits data today. "
    "Marie Curie won the Nobel Prize twice, in 1903 and again in 1911."
)

#: Gap between tiled excerpts. Long enough that a segmenter does not join two copies into one region.
TILE_GAP_SECONDS = 0.45
#: The harness renders its source video at this rate; the pipeline extracts back to 16 kHz.
SOURCE_RATE_HZ = 16_000


def digest(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as handle:
        rate = handle.getframerate()
        frames = handle.readframes(handle.getnframes())
        channels = handle.getnchannels()
    data = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    if channels == 2:
        data = data.reshape(-1, 2).mean(axis=1)
    return data, rate


def _resample(samples: np.ndarray, rate: int, target: int) -> np.ndarray:
    if rate == target:
        return samples
    duration = samples.size / rate
    target_length = int(round(duration * target))
    source_index = np.linspace(0.0, samples.size - 1, target_length)
    return np.interp(source_index, np.arange(samples.size), samples).astype(np.float32)


def build_source_audio(language: str, target_seconds: float, destination: Path) -> dict:
    """Tile the authorised recordings to `target_seconds` with deterministic gaps."""
    source = SOURCES[language]
    clips: list[np.ndarray] = []
    scripts: list[str] = []
    inputs: list[dict] = []
    for path, script in zip(source.files, source.scripts, strict=False):
        samples, rate = read_wav(path)
        samples = _resample(samples, rate, SOURCE_RATE_HZ)
        clips.append(samples)
        scripts.append(script)
        inputs.append({"file": str(path.relative_to(REPO_ROOT)), "sha256": digest(path), "script": script})

    gap = np.zeros(int(TILE_GAP_SECONDS * SOURCE_RATE_HZ), dtype=np.float32)
    total = sum(clip.size for clip in clips) + gap.size * len(clips)
    repeats = max(1, int(np.ceil(target_seconds * SOURCE_RATE_HZ / total)))
    pieces: list[np.ndarray] = []
    spoken: list[tuple[float, float, str]] = []
    cursor = 0
    for _ in range(repeats):
        for clip, script in zip(clips, scripts, strict=False):
            pieces.append(clip)
            start = cursor / SOURCE_RATE_HZ
            end = (cursor + clip.size) / SOURCE_RATE_HZ
            if start >= target_seconds:
                break
            spoken.append((round(start, 3), round(min(end, target_seconds), 3), script))
            cursor += clip.size
            pieces.append(gap)
            cursor += gap.size

    audio = np.concatenate(pieces)[: int(target_seconds * SOURCE_RATE_HZ)]
    write_wav(destination, audio, SOURCE_RATE_HZ)
    reference = " ".join(script for start, _end, script in spoken if start < target_seconds)
    return {
        "path": str(destination),
        "sha256": digest(destination),
        "sample_rate": SOURCE_RATE_HZ,
        "requested_seconds": target_seconds,
        "actual_seconds": round(audio.size / SOURCE_RATE_HZ, 3),
        "inputs": inputs,
        "construction": (
            f"tiled {source.id} excerpts with {TILE_GAP_SECONDS}s silence, "
            f"{repeats} pass(es), trimmed to the requested duration"
        ),
        "reference_transcript": reference,
        "spoken_spans": spoken,
        "licence": source.licence,
        "conditions": list(source.conditions),
    }


def _decode_media(path: Path, target_rate: int = SOURCE_RATE_HZ) -> np.ndarray:
    """Decode any container to mono float samples with PyAV (the same library the worker ingests with)."""
    import av

    with av.open(str(path)) as container:
        stream = container.streams.audio[0]
        resampler = av.AudioResampler(format="s16", layout="mono", rate=target_rate)
        frames = []
        for frame in container.decode(stream):
            for converted in resampler.resample(frame):
                frames.append(np.frombuffer(bytes(converted.planes[0]), dtype="<i2").astype(np.float32) / 32768.0)
        for converted in resampler.resample(None):
            frames.append(np.frombuffer(bytes(converted.planes[0]), dtype="<i2").astype(np.float32) / 32768.0)
    if not frames:
        raise RuntimeError(f"could not decode any audio from {path}")
    return np.concatenate(frames)


def build_condition_audio(condition: str, destination: Path, seconds: float = 30.0) -> dict:
    """Build the four content conditions the phase must cover, from authorised material only."""
    from ..audio.loudness import pink_ish_noise
    from ..audio.spectral import rms_dbfs

    if condition == "multi_speaker":
        # Two genuinely different voices, both with a known transcript: a human reader (LibriVox) and the
        # licensed Kokoro voice this repository rendered in Phase 05. The second speaker is synthetic, and
        # the report says so — what it is not is an invented transcript.
        left, _ = read_wav(SOURCES["en-US"].files[0])
        left = _resample(left, 16000, SOURCE_RATE_HZ)
        right, right_rate = read_wav(PHASE05_AUDIO / "en-US.wav")
        right = _resample(right, right_rate, SOURCE_RATE_HZ)
        gap = np.zeros(int(TILE_GAP_SECONDS * SOURCE_RATE_HZ), dtype=np.float32)
        pieces, spans, heard = [], [], []
        cursor = 0
        # The Phase 05 en-US track is itself a two-voice script (af_heart / am_eric) whose text is recorded
        # in `tts/evaluate.py`; using that text is what keeps the reference real rather than invented.
        speakers = (
            ("SPK_1", left, SOURCES["en-US"].scripts[0]),
            ("SPK_2", right, PHASE05_EN_SCRIPT),
        )
        while cursor < seconds * SOURCE_RATE_HZ:
            for label, clip, script in speakers:
                pieces.append(clip)
                spans.append(
                    {
                        "start": round(cursor / SOURCE_RATE_HZ, 3),
                        "end": round((cursor + clip.size) / SOURCE_RATE_HZ, 3),
                        "text": script,
                        "speaker": label,
                    }
                )
                heard.append(script)
                cursor += clip.size + gap.size
                pieces.append(gap)
                if cursor >= seconds * SOURCE_RATE_HZ:
                    break
        audio = np.concatenate(pieces)[: int(seconds * SOURCE_RATE_HZ)]
        reference = " ".join(heard)
        construction = "alternating LibriVox (human, Austen) and the Phase 05 two-voice Kokoro support script"
        conditions = ["clean", "multi-speaker", "one human and one synthetic voice"]
    elif condition == "noisy":
        base = build_source_audio("en-US", seconds, destination)
        audio, _ = read_wav(destination)
        noise = pink_ish_noise(audio.size / SOURCE_RATE_HZ, SOURCE_RATE_HZ, seed=11) * 0.02
        target_snr_db = 10.0
        speech_rms = float(np.sqrt(np.mean(audio**2))) or 1e-6
        noise_rms = float(np.sqrt(np.mean(noise**2))) or 1e-6
        scaled = noise * (speech_rms / noise_rms) / (10 ** (target_snr_db / 20.0))
        mixed = (audio + scaled).astype(np.float32)
        write_wav(destination, mixed, SOURCE_RATE_HZ)
        return {
            **base,
            "path": str(destination),
            "sha256": digest(destination),
            "condition": "noisy",
            "construction": (
                f"{base['construction']} plus deterministic pink noise at a measured "
                f"~{target_snr_db:.0f} dB SNR"
            ),
            "measured_snr_db": round(
                20 * np.log10(speech_rms / (float(np.sqrt(np.mean(scaled**2))) or 1e-6)), 2
            ),
            "speech_rms_dbfs": round(rms_dbfs(audio), 2),
        }
    elif condition == "educational":
        audio, repeats = _synthesise_script(EDUCATIONAL_SCRIPT, destination, seconds)
        reference = " ".join([EDUCATIONAL_SCRIPT] * repeats)
        construction = f"Kokoro-82M (Apache-2.0) reading an educational script, looped {repeats}x to {seconds:.0f} s"
        conditions = ["clean", "single-speaker", "educational", "numbers and proper nouns"]
        spans = None
    else:
        raise ValueError(f"unknown condition {condition!r}")

    write_wav(destination, audio, SOURCE_RATE_HZ)
    if spans is None:
        # One span per sentence; the sentence boundaries are known because we wrote the script.
        spans = []
        cursor = 0.0
        for sentence in reference.split(". "):
            words = len(sentence.split())
            duration = max(0.6, words / 2.6)
            spans.append((round(cursor, 3), round(cursor + duration, 3), sentence))
            cursor += duration + 0.2
    if spans and isinstance(spans[0], dict):
        spoken_spans = [(row["start"], row["end"], row["text"]) for row in spans]
        speaker_spans = spans
    else:
        spoken_spans = spans
        speaker_spans = None
    return {
        "path": str(destination),
        "sha256": digest(destination),
        "sample_rate": SOURCE_RATE_HZ,
        "requested_seconds": seconds,
        "actual_seconds": round(audio.size / SOURCE_RATE_HZ, 3),
        "construction": construction,
        "condition": condition,
        "reference_transcript": reference,
        "spoken_spans": spoken_spans,
        "speaker_spans": speaker_spans,
        "source_speakers": len({row["speaker"] for row in speaker_spans}) if speaker_spans else 1,
        "conditions": conditions,
        "licence": "public domain (LibriVox) or Kokoro-82M Apache-2.0 output",
        "inputs": [],
    }


#: The first lines of the 1961 inaugural address, which is what the JFK fixture contains.
JFK_SCRIPT = (
    "Vice President Johnson, Mr. Speaker, Mr. Chief Justice, President Eisenhower, "
    "Vice President Nixon, President Truman, reverend clergy, fellow citizens."
)


def _synthesise_script(script: str, destination: Path, seconds: float) -> tuple[np.ndarray, int]:
    """Render the educational script with the licensed local engine, trimming or looping to `seconds`."""
    from ..tts.adapter import SynthesisAdapter
    from ..tts.registry import build_provider

    work = destination.with_suffix(".tts.wav")
    adapter = SynthesisAdapter(chain=build_provider())
    adapter.synthesize(script, language="en-US", destination=work)
    samples, rate = read_wav(work)
    samples = _resample(samples, rate, SOURCE_RATE_HZ)
    repeats = max(1, int(np.ceil(seconds * SOURCE_RATE_HZ / max(1, samples.size))))
    if repeats > 1:
        samples = np.tile(samples, repeats)
    work.unlink(missing_ok=True)
    return samples[: int(seconds * SOURCE_RATE_HZ)], repeats


def _pyav_source_video(audio_path: Path, destination: Path, seconds: float) -> dict:
    """Build the fixture with PyAV when there is no ffmpeg binary.

    The acceptance fixture is a test pattern over real speech, and it exists so the *pipeline* can be exercised —
    not so that a container image without the ffmpeg CLI cannot run the tests at all. PyAV ships the same encoders
    as a library, so the fixture is built from numpy frames and the recording is muxed under them.
    """
    import av
    import numpy as np

    rate, width, height = 12, 640, 360
    frames = max(1, int(round(seconds * rate)))
    container = av.open(str(destination), mode="w")
    try:
        try:
            video = container.add_stream("libx264", rate=rate)
        except Exception:
            video = container.add_stream("mpeg4", rate=rate)
        video.width, video.height = width, height
        video.pix_fmt = "yuv420p"

        source = av.open(str(audio_path))
        audio_in = source.streams.audio[0]
        audio_rate = audio_in.rate or 16_000
        audio_out = container.add_stream("aac", rate=audio_rate)

        for index in range(frames):
            picture = np.zeros((height, width, 3), dtype=np.uint8)
            picture[:, :, 0] = (np.arange(width) * 255 // width).astype(np.uint8)[None, :]
            # A moving band, kept inside the uint8 range: numpy 2 raises instead of wrapping, which is how this
            # off-by-256 was found the first time the fallback ran in CI.
            picture[:, :, 1] = np.uint8((index * 4) % 256)
            picture[:, :, 2] = np.uint8(64)
            for frame in video.encode(av.VideoFrame.from_ndarray(picture, format="rgb24")):
                container.mux(frame)
        for frame in video.encode():
            container.mux(frame)

        resampler = av.AudioResampler(format="fltp", layout="mono", rate=audio_rate)
        for frame in source.decode(audio_in):
            for resampled in resampler.resample(frame):
                for packet in audio_out.encode(resampled):
                    container.mux(packet)
        for packet in audio_out.encode():
            container.mux(packet)
        source.close()
    finally:
        container.close()
    return {
        "path": str(destination),
        "sha256": digest(destination),
        "seconds": seconds,
        "video": f"numpy pattern {width}x{height}@{rate}fps, pyav",
        "audio": f"aac {audio_rate} from the authorised source, pyav",
    }


def build_source_video(audio_path: Path, destination: Path, seconds: float) -> dict:
    """Mux the source audio under a deterministic test pattern, using the worker's own FFmpeg."""
    from ..render import bin as bin_module

    tools = bin_module.resolve()
    if not tools.available:
        return _pyav_source_video(audio_path, destination, seconds)
    command = [
        tools.ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"testsrc2=size=640x360:rate=12:duration={seconds:.3f}",
        "-i",
        str(audio_path),
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "96k",
        "-shortest",
        str(destination),
    ]
    import subprocess

    subprocess.run(command, check=True, capture_output=True, timeout=900)
    return {
        "path": str(destination),
        "sha256": digest(destination),
        "seconds": seconds,
        "video": "testsrc2 640x360@12fps, libx264 ultrafast",
        "audio": "aac 96k from the authorised 16 kHz source",
    }


def probe_duration(media: Path) -> dict:
    """Container duration, measured by FFmpeg itself (there is no ffprobe in this image)."""
    import re
    import subprocess

    from ..render import bin as bin_module

    tools = bin_module.resolve()
    result = subprocess.run(
        [tools.ffmpeg, "-hide_banner", "-i", str(media)], capture_output=True, text=True, timeout=300
    )
    match = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.\d+)", result.stderr)
    if not match:
        return {"seconds": None, "method": "ffmpeg -i", "found": False}
    hours, minutes, seconds = match.groups()
    return {
        "seconds": round(int(hours) * 3600 + int(minutes) * 60 + float(seconds), 3),
        "method": "ffmpeg -i (ffprobe is not present in this image)",
        "found": True,
    }


def manifest() -> dict:
    """What every fixture was built from, so a run can be reproduced."""
    return {
        "sources": {
            language: {
                "id": source.id,
                "licence": source.licence,
                "conditions": list(source.conditions),
                "files": [
                    {"file": str(path.relative_to(REPO_ROOT)), "sha256": digest(path) if path.exists() else None}
                    for path in source.files
                ],
                "scripts": list(source.scripts),
            }
            for language, source in SOURCES.items()
        },
        "tile_gap_seconds": TILE_GAP_SECONDS,
        "source_rate_hz": SOURCE_RATE_HZ,
    }


def write_json(path: Path, payload: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
    return path
