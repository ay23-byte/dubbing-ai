"""Usage and cost accounting.

Two rules decide the design:

1. **Measure, do not estimate.** Input characters and output characters are counted from the batch and
   the response. Tokens come from the vendor's own `usage` block when it sends one; when it does not,
   tokens stay `None` rather than being guessed from a character ratio.
2. **Never report a price we do not have.** A model with no verified price yields `cost_status:
   "unknown"` and `cost_usd: null`. Reporting `0.0` would read as "free", which is the opposite of
   unknown, and a billing report built on it would be wrong in the expensive direction.

Prices come from the capability registry (with the date they were checked) or from deployment
configuration (`MT_PRICE_<PROVIDER>_INPUT_PER_MTOK`, `..._OUTPUT_PER_MTOK`, `..._PER_MCHAR`), so a
negotiated rate can be entered without a code change.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from .capabilities import ModelSpec, ProviderCapability
from .types import Usage

#: Token-priced models are billed per 1M tokens; character-priced models per 1M characters.
TOKEN_DIVISOR = Decimal(1_000_000)
CHAR_DIVISOR = Decimal(1_000_000)

CostStatus = str  # "known" | "unknown" | "free"


@dataclass(frozen=True)
class PriceQuote:
    """The rate used for a run, and where it came from."""

    provider: str
    model: str
    pricing: str
    input_per_mtok: Decimal | None = None
    output_per_mtok: Decimal | None = None
    per_mchar: Decimal | None = None
    source: str = "registry"

    @property
    def usable(self) -> bool:
        if self.pricing == "free":
            return True
        if self.pricing == "per_token":
            return self.input_per_mtok is not None and self.output_per_mtok is not None
        if self.pricing in {"per_char", "subscription"}:
            return self.per_mchar is not None
        return False

    def as_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "pricing": self.pricing,
            "input_per_mtok": float(self.input_per_mtok) if self.input_per_mtok is not None else None,
            "output_per_mtok": float(self.output_per_mtok) if self.output_per_mtok is not None else None,
            "per_mchar": float(self.per_mchar) if self.per_mchar is not None else None,
            "source": self.source,
        }


@dataclass(frozen=True)
class CostReport:
    """What a run cost, or why we cannot say."""

    cost_usd: Decimal | None
    status: CostStatus
    detail: str
    quote: PriceQuote

    def as_dict(self) -> dict[str, Any]:
        return {
            "cost_usd": float(self.cost_usd) if self.cost_usd is not None else None,
            "cost_status": self.status,
            "detail": self.detail,
            "price": self.quote.as_dict(),
        }


def _decimal(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def resolve_price(
    capability: ProviderCapability,
    model: ModelSpec,
    *,
    env: Mapping[str, str] | None = None,
) -> PriceQuote:
    """Registry price, overridden by configuration when present."""
    source = dict(env or {})
    prefix = f"MT_PRICE_{capability.name.upper()}"
    override_input = _decimal(source.get(f"{prefix}_INPUT_PER_MTOK"))
    override_output = _decimal(source.get(f"{prefix}_OUTPUT_PER_MTOK"))
    override_char = _decimal(source.get(f"{prefix}_PER_MCHAR"))
    configured = any(value is not None for value in (override_input, override_output, override_char))

    if capability.pricing == "per_token":
        price_in = override_input if override_input is not None else _decimal(model.input_price)
        price_out = override_output if override_output is not None else _decimal(model.output_price)
        return PriceQuote(
            provider=capability.name,
            model=model.name,
            pricing="per_token",
            input_per_mtok=price_in,
            output_per_mtok=price_out,
            source="configured" if configured else f"registry ({model.pricing_note or 'vendor list price'})",
        )
    if capability.pricing in {"per_char", "subscription"}:
        per_char = override_char if override_char is not None else _decimal(model.price_per_mchar)
        return PriceQuote(
            provider=capability.name,
            model=model.name,
            pricing=capability.pricing,
            per_mchar=per_char,
            source="configured" if configured else f"registry ({model.pricing_note or 'vendor list price'})",
        )
    return PriceQuote(provider=capability.name, model=model.name, pricing="free", source="local inference")


def price_usage(usage: Usage, quote: PriceQuote) -> CostReport:
    """Cost of `usage` at `quote`, or an explicit "unknown"."""
    if quote.pricing == "free":
        return CostReport(Decimal(0), "free", "local inference: cost is compute, not currency", quote)
    if not quote.usable:
        return CostReport(
            None,
            "unknown",
            f"no verified price for {quote.provider}/{quote.model}; set "
            f"MT_PRICE_{quote.provider.upper()}_" + ("PER_MCHAR" if quote.pricing != "per_token" else "INPUT_PER_MTOK"),
            quote,
        )
    input_rate = _decimal(quote.input_per_mtok)
    output_rate = _decimal(quote.output_per_mtok)
    if quote.pricing == "per_token":
        if usage.input_tokens is None or usage.output_tokens is None:
            return CostReport(
                None,
                "unknown",
                "the provider did not report token usage, so a token-priced cost cannot be computed",
                quote,
            )
        if input_rate is None or output_rate is None:
            return CostReport(None, "unknown", "the price for one side of the token count is missing", quote)
        total = (
            Decimal(usage.input_tokens) * input_rate / TOKEN_DIVISOR
            + Decimal(usage.output_tokens) * output_rate / TOKEN_DIVISOR
        )
        return CostReport(
            total,
            "known",
            f"{usage.input_tokens} input + {usage.output_tokens} output tokens at {quote.source}",
            quote,
        )
    # A rate may arrive as a string (environment overrides, a stored row): coerce once, here, rather
    # than trusting every caller to hand over a Decimal.
    per_mchar = _decimal(quote.per_mchar)
    if per_mchar is None:
        return CostReport(None, "unknown", "the character price is not a number", quote)
    # Character-priced APIs bill the text they were sent, not what they returned.
    billed = usage.input_chars
    total = Decimal(billed) * per_mchar / CHAR_DIVISOR
    return CostReport(total, "known", f"{billed} characters at {quote.source}", quote)


@dataclass
class RunAccounting:
    """Accumulated usage for one translation run."""

    usage: Usage = field(default_factory=Usage)
    attempts: int = 0
    fallbacks: int = 0

    def add(self, usage: Usage) -> None:
        self.usage = self.usage.merge(usage)

    def as_dict(self) -> dict[str, Any]:
        return {**self.usage.as_dict(), "attempts": self.attempts, "fallbacks_used": self.fallbacks}


def summarise(accounting: RunAccounting, cost: CostReport) -> dict[str, Any]:
    return {"usage": accounting.as_dict(), "cost": cost.as_dict()}
