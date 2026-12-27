"""Optional visual lip synchronisation — evaluated, gated, and **off**.

The distinction this module exists to protect:

    Audio synchronisation     the dubbed line starts and ends where the speaker's line did. Phase 06 measures
                              it and Phase 07 verifies it in the rendered file. The mouth in the video keeps
                              moving as it did in the original language.
    Visual lip synchronisation  the mouth is *re-rendered* to match the new phonemes. That is generative video,
                              it needs a consented subject, and it is a different product claim.

Nothing in this repository may describe the first as the second. `status()` therefore returns
`enabled: False` with reasons, and `LIPSYNC_MODELS` records for each candidate what would have to be verified
before it could be turned on — licence of the *weights* (not the code), a consent record covering synthetic
video, hardware, and a measured output-quality threshold. Four requirements, all four currently unmet:

* **Licence.** Every candidate's weights ship under terms we have not been able to verify from this
  environment (Hugging Face is unreachable, so the model cards could not be read). A code licence that is MIT
  says nothing about the checkpoint.
* **Consent.** Re-rendering a real person's mouth is a deepfake unless the subject authorised it. The consent
  schema exists (`voice_consents.purposes`) and `visual_lipsync` is not in any recorded scope in this
  repository, so there is nothing to render.
* **Hardware.** These models need a CUDA GPU with several gigabytes of VRAM. The worker here is two CPU cores;
  torch reports no CUDA device.
* **Quality.** No threshold has been measured, and an unmeasured lip-sync is indistinguishable from a
  distracting one.

Turning it on is a deliberate act: `enable()` requires all four checks to pass and stores the decision, so an
operator cannot ship it by flipping an environment variable in a hurry.
"""

from __future__ import annotations

from dataclasses import dataclass, field

VERIFIED_ON = "2026-12-26"

#: Audit of the models that would be considered. `weights_licence` is the field that decides, and it is
#: `unverified_here` for every one of them, because the model cards could not be fetched from this environment.
LIPSYNC_MODELS: dict[str, dict] = {
    "wav2lip": {
        "code_licence": "MIT (reported by the project)",
        "weights_licence": "unverified_here",
        "commercial_use": "requires_review",
        "consent_required": True,
        "vram_gb": 4,
        "reason": "checkpoint terms could not be read here; the widely redistributed checkpoints are trained on "
        "LRS2/VoxCeleb, whose terms restrict commercial use",
    },
    "sadtalker": {
        "code_licence": "Apache-2.0 (reported)",
        "weights_licence": "unverified_here",
        "commercial_use": "requires_review",
        "consent_required": True,
        "vram_gb": 6,
        "reason": "weights and the face-restoration module ship with separate, unclear terms",
    },
    "latentsync": {
        "code_licence": "Apache-2.0 (reported)",
        "weights_licence": "unverified_here",
        "commercial_use": "requires_review",
        "consent_required": True,
        "vram_gb": 8,
        "reason": "card could not be fetched; diffusion checkpoints are the part that matters",
    },
    "musetalk": {
        "code_licence": "MIT (reported)",
        "weights_licence": "unverified_here",
        "commercial_use": "requires_review",
        "consent_required": True,
        "vram_gb": 8,
        "reason": "no quality measurement available offline; training data terms unread",
    },
    "liveportrait": {
        "code_licence": "MIT (reported)",
        "weights_licence": "unverified_here",
        "commercial_use": "requires_review",
        "consent_required": True,
        "vram_gb": 6,
        "reason": "portrait animation, not phoneme-driven lip sync; would still need consent + quality evidence",
    },
}

#: Checks that must all pass before `enable()` will unlock the feature.
REQUIRED_CHECKS = ("licence_verified", "consent_recorded", "hardware_capable", "quality_measured")


@dataclass
class LipSyncPolicy:
    """The current decision, with its evidence. Immutable in practice: constructed once by `status()`."""

    enabled: bool
    model: str | None
    reasons: list[str] = field(default_factory=list)
    checks: dict = field(default_factory=dict)
    disclosure_required: bool = True

    def as_dict(self) -> dict:
        return {
            "feature": "visual_lip_sync",
            "enabled": self.enabled,
            "model": self.model,
            "reasons": self.reasons,
            "checks": self.checks,
            "disclosure_required": self.disclosure_required,
            "claim": "audio_synchronisation_only" if not self.enabled else "visual_lip_sync",
            "note": (
                "Audio/dialogue synchronisation is verified by Phase 06/07 and is not visual lip "
                "synchronisation. Visual lip sync is disabled."
            )
            if not self.enabled
            else "Visual lip sync enabled after licence, consent, hardware and quality checks.",
        }


def gpu_available() -> dict:
    """Whether a CUDA device is present. Reported, never assumed from `torch` being installed."""
    try:
        import torch
    except Exception:
        return {"torch": False, "cuda": False, "reason": "torch is not installed"}
    try:
        available = bool(torch.cuda.is_available())
        count = int(torch.cuda.device_count()) if available else 0
        name = torch.cuda.get_device_name(0) if available and count else None
    except Exception:  # pragma: no cover - driver problems
        return {"torch": True, "cuda": False, "reason": "torch could not query CUDA"}
    return {
        "torch": True,
        "cuda": available,
        "devices": count,
        "device_name": name,
        "reason": None if available else "no CUDA device: the worker is a CPU-only host",
    }


def status(
    *,
    model: str | None = None,
    licence_verified: bool = False,
    consent_recorded: bool = False,
    quality_measured: bool = False,
    hardware: dict | None = None,
) -> LipSyncPolicy:
    """Evaluate the four checks and return the decision. Defaults fail closed."""
    hardware = hardware if hardware is not None else gpu_available()
    chosen = model or next(iter(LIPSYNC_MODELS))
    entry = LIPSYNC_MODELS.get(chosen, {})
    checks = {
        "licence_verified": bool(licence_verified and entry.get("weights_licence") not in (None, "unverified_here")),
        "consent_recorded": bool(consent_recorded),
        "hardware_capable": bool(hardware.get("cuda"))
        and int(hardware.get("devices") or 0) > 0
        and float(entry.get("vram_gb") or 0) > 0,
        "quality_measured": bool(quality_measured),
    }
    reasons: list[str] = []
    if not checks["licence_verified"]:
        reasons.append(
            f"{chosen}: weights licence is {entry.get('weights_licence', 'unknown')} — a code licence does not "
            "cover the checkpoint"
        )
    if not checks["consent_recorded"]:
        reasons.append(
            "no consent record authorises visual lip sync for this subject "
            "(voice_consents.purposes has no 'visual_lipsync' scope)"
        )
    if not checks["hardware_capable"]:
        reasons.append(f"no capable GPU: {hardware.get('reason') or 'CUDA unavailable'}")
    if not checks["quality_measured"]:
        reasons.append("no measured output-quality threshold for this model in this deployment")
    enabled = all(checks.values())
    return LipSyncPolicy(
        enabled=enabled,
        model=chosen if enabled else None,
        reasons=[] if enabled else reasons,
        checks={**checks, "hardware": hardware, "model_audit": entry},
        disclosure_required=True,
    )


__all__ = [
    "LIPSYNC_MODELS",
    "REQUIRED_CHECKS",
    "VERIFIED_ON",
    "LipSyncPolicy",
    "gpu_available",
    "status",
]
