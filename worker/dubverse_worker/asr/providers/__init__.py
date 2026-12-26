"""Concrete ASR engines. Each one fails loudly when it cannot run; none fabricates output."""

from .faster_whisper_provider import FasterWhisperProvider, FasterWhisperUnavailable
from .hosted_whisper_provider import HostedAsrNotConfigured, HostedWhisperProvider
from .pocketsphinx_provider import PocketsphinxProvider, PocketsphinxUnavailable

__all__ = [
    "FasterWhisperProvider",
    "FasterWhisperUnavailable",
    "HostedAsrNotConfigured",
    "HostedWhisperProvider",
    "PocketsphinxProvider",
    "PocketsphinxUnavailable",
]
