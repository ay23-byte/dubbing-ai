"""Hosted Whisper-compatible HTTP APIs (OpenAI `/v1/audio/transcriptions`, Groq, local servers).

Constraints that are deliberate, not incidental:

  * **HTTPS only** and a host allow-list. A transcript request carries customer audio; sending it to an
    arbitrary URL from configuration would be an exfiltration path.
  * **Fail closed.** No key or no base URL → `ProviderNotConfigured` before any audio is read. A 4xx/5xx
    → `AsrError` with the status; never an empty transcript.
  * **Metered (§R7).** Any hosted call spends money, so `MONTHLY_SPEND_CAP_USD` must be set and the
    provider is only constructed when a cap exists.
  * **Response capped** at 16 MiB and parsed strictly; `verbose_json` is requested so word timings and
    detected language come from the service rather than being inferred.

Implemented with `urllib` from the standard library: no new runtime dependency and no hidden retries.
"""

from __future__ import annotations

import json
import mimetypes
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

from ..types import AsrError, AsrResult, AsrSegment, AsrWord

#: Refuse responses above this size: a transcript of a 60-minute file is far smaller.
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
#: A hosted call may take a while for long audio, but not forever.
TIMEOUT_SECONDS = 300
#: Hosts this adapter will talk to unless the deployment adds its own in allowlist config.
DEFAULT_ALLOWED_HOSTS = ("api.openai.com", "api.groq.com")


class HostedAsrNotConfigured(AsrError):
    code = "PROVIDER_NOT_CONFIGURED"


class HostedWhisperProvider:
    """`POST {base_url}/audio/transcriptions` with `response_format=verbose_json`."""

    name = "hosted_whisper"

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str = "whisper-1",
        allowed_hosts: tuple[str, ...] = DEFAULT_ALLOWED_HOSTS,
        spend_cap_usd: float = 0.0,
        timeout_seconds: float = TIMEOUT_SECONDS,
    ) -> None:
        if not api_key:
            raise HostedAsrNotConfigured(
                "no API key is configured for the hosted ASR provider",
                details={"code": "PROVIDER_NOT_CONFIGURED", "provider": self.name},
            )
        if spend_cap_usd <= 0:
            raise HostedAsrNotConfigured(
                "hosted ASR is metered: set MONTHLY_SPEND_CAP_USD before enabling it (rule R7)",
                details={"code": "SPEND_CAP_REQUIRED", "provider": self.name},
            )

        parsed = urllib.parse.urlparse(base_url)
        if parsed.scheme != "https":
            raise HostedAsrNotConfigured(
                "the hosted ASR endpoint must use https",
                details={"code": "PROVIDER_URL_INSECURE", "url": base_url},
            )
        if parsed.hostname not in allowed_hosts:
            raise HostedAsrNotConfigured(
                f"{parsed.hostname} is not in the ASR host allow-list",
                details={"code": "PROVIDER_HOST_NOT_ALLOWED", "host": parsed.hostname},
            )

        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model_name = model
        self.timeout_seconds = timeout_seconds

    @property
    def model(self) -> str:
        return self.model_name

    def transcribe(
        self,
        audio_path: str | Path,
        *,
        language: str | None = None,
        language_hint: str | None = None,
    ) -> AsrResult:
        source = Path(audio_path)
        if not source.is_file():
            raise AsrError("the audio file for transcription is missing", details={"code": "ASR_INPUT_MISSING"})

        boundary = f"----dubverse{uuid.uuid4().hex}"
        fields = {
            "model": self.model_name,
            "response_format": "verbose_json",
            "timestamp_granularities[]": "word",
        }
        requested = language or language_hint
        if requested:
            fields["language"] = requested.split("-")[0].lower()

        body = bytearray()
        for name, value in fields.items():
            body += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n".encode()
        mime = mimetypes.guess_type(source.name)[0] or "audio/wav"
        body += (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{source.name}\"\r\n"
            f"Content-Type: {mime}\r\n\r\n"
        ).encode()
        body += source.read_bytes()
        body += f"\r\n--{boundary}--\r\n".encode()

        request = urllib.request.Request(
            f"{self.base_url}/audio/transcriptions",
            data=bytes(body),
            method="POST",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "Content-Length": str(len(body)),
            },
        )

        try:
            with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                payload = response.read(MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as error:
            detail = error.read(2000).decode("utf-8", errors="replace")
            raise AsrError(
                f"the hosted ASR provider returned HTTP {error.code}",
                details={"code": "ASR_PROVIDER_HTTP_ERROR", "status": error.code, "body": detail[:500]},
            ) from error
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise AsrError(
                f"the hosted ASR provider could not be reached: {error}",
                details={"code": "ASR_PROVIDER_UNREACHABLE", "provider": self.name},
            ) from error

        if len(payload) > MAX_RESPONSE_BYTES:
            raise AsrError(
                "the hosted ASR response exceeded the size cap",
                details={"code": "ASR_RESPONSE_TOO_LARGE", "max_bytes": MAX_RESPONSE_BYTES},
            )

        try:
            parsed = json.loads(payload)
        except json.JSONDecodeError as error:
            raise AsrError(
                "the hosted ASR response was not JSON",
                details={"code": "ASR_PROVIDER_BAD_RESPONSE"},
            ) from error

        return _result_from_verbose_json(parsed, provider=self.name, model=self.model_name)


def _result_from_verbose_json(payload: dict, *, provider: str, model: str) -> AsrResult:
    """Map `verbose_json` into the internal shapes, keeping only measured timings."""
    words: list[AsrWord] = []
    for word in payload.get("words") or []:
        text = str(word.get("word", "")).strip()
        if not text:
            continue
        words.append(
            AsrWord(
                text=text,
                start=float(word.get("start", 0.0)),
                end=float(word.get("end", 0.0)),
                confidence=float(word["probability"]) if "probability" in word else None,
            )
        )

    segments: list[AsrSegment] = []
    for raw in payload.get("segments") or []:
        text = str(raw.get("text", "")).strip()
        if not text:
            continue
        start = float(raw.get("start", 0.0))
        end = float(raw.get("end", 0.0))
        segment_words = tuple(
            word for word in words if word.start >= start - 0.05 and word.end <= end + 0.05
        )
        segments.append(
            AsrSegment(
                index=len(segments),
                start=start,
                end=end,
                text=text,
                words=segment_words,
                confidence=float(raw["avg_logprob"]) if raw.get("avg_logprob") is not None else None,
            )
        )

    if not segments and words:
        # Some servers return words only: synthesise one segment so nothing is lost.
        segments.append(
            AsrSegment(
                index=0,
                start=words[0].start,
                end=words[-1].end,
                text=" ".join(word.text for word in words),
                words=tuple(words),
            )
        )

    duration = float(payload.get("duration") or (segments[-1].end if segments else 0.0))
    return AsrResult(
        provider=provider,
        model=model,
        language=str(payload.get("language") or "und"),
        language_probability=None,
        segments=tuple(segments),
        duration_seconds=duration,
        metadata={"response_format": "verbose_json", "task": payload.get("task")},
    )
