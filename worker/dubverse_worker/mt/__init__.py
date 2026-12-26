"""Multilingual translation engine (Phase 04).

Entry points, roughly in the order a caller meets them:

```python
from dubverse_worker.mt import (
    TranslationOptions, translate_segments,        # run
    registry,                                       # which provider, whether it is allowed
    glossary, prompts, qa, editor, usage,           # the parts
)
```

Design rules that hold across the package:

* **A translation is data with provenance**, not a string: provider, model, tone, prompt version, source
  hash, flags and cost travel with it (`types.TranslatedSegment`).
* **Untrusted input stays data.** Transcript text is delimited and neutralised, and an answer that echoed
  an instruction is flagged (`prompts`, `qa`).
* **Refusal beats invention.** An unsupported pair, an unconfigured provider, a truncated batch or an
  altered number produces an error, an empty flagged segment, or a review flag — never guessed text.
"""

from __future__ import annotations

from .capabilities import DEFAULT_REGISTRY, CapabilityRegistry, ProviderCapability
from .editor import EditResult, RegenerationPlan, apply_edit, plan_regeneration
from .glossary import Glossary, GlossaryTerm, parse_glossary
from .languages import LANGUAGES, TONES, resolve, resolve_tone
from .pipeline import TranslationOptions, TranslationOutcome, translate_segments
from .registry import availability_report, build_chain, build_provider, settings
from .types import (
    BatchRequest,
    LengthDecision,
    MtError,
    ProviderResponse,
    TranslatedSegment,
    TranslationSegment,
    Usage,
)
from .usage import CostReport, RunAccounting, price_usage, resolve_price

__all__ = [
    "DEFAULT_REGISTRY",
    "LANGUAGES",
    "TONES",
    "BatchRequest",
    "CapabilityRegistry",
    "CostReport",
    "EditResult",
    "Glossary",
    "GlossaryTerm",
    "LengthDecision",
    "MtError",
    "ProviderCapability",
    "ProviderResponse",
    "RegenerationPlan",
    "RunAccounting",
    "TranslatedSegment",
    "TranslationOptions",
    "TranslationOutcome",
    "TranslationSegment",
    "Usage",
    "apply_edit",
    "availability_report",
    "build_chain",
    "build_provider",
    "parse_glossary",
    "plan_regeneration",
    "price_usage",
    "resolve",
    "resolve_price",
    "resolve_tone",
    "settings",
    "translate_segments",
]
