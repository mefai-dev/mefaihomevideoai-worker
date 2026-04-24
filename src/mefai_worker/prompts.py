"""Motion-preset prompt construction for MEFAI Home Worker jobs.

A job arrives from the VPS with a `motion_preset` enum plus optional
`style_hint` / `token_symbol`. The daemon translates that into the
positive / negative prompt pair that ComfyUI's text-encode nodes expect.

Two builders live here:

  * `build_prompts` - the historical image-mode builder. Short, blunt,
    tuned for SDXL Turbo's 4-step sampler. Left unchanged so the legacy
    SDXL workflow keeps producing the same visuals.
  * `build_video_prompts` - the video-mode builder used by the Wan 2.2
    and CogVideoX workflows. Emits a richer, cinematic positive prompt
    with a 9:16 / 24fps coda and a motion-aware negative prompt.

Keeping this logic in one small module means:
  * The 16 presets are testable in isolation without touching GPU code.
  * Adding a new preset is a single-file diff.
  * Prompt drift between the VPS and the worker is impossible - the
    worker is the source of truth for what each preset means.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Final


class MotionPreset(StrEnum):
    """Sixteen named motion presets exposed by the VPS API."""

    PUMP_IT = "PUMP_IT"
    DUMP_IT = "DUMP_IT"
    BULL_RUN = "BULL_RUN"
    BEAR_MARKET = "BEAR_MARKET"
    MOON = "MOON"
    CRASH = "CRASH"
    RALLY = "RALLY"
    CORRECTION = "CORRECTION"
    BREAKOUT = "BREAKOUT"
    BREAKDOWN = "BREAKDOWN"
    SIDEWAYS = "SIDEWAYS"
    VOLATILE = "VOLATILE"
    STEADY_CLIMB = "STEADY_CLIMB"
    CAPITULATION = "CAPITULATION"
    EUPHORIA = "EUPHORIA"
    ACCUMULATION = "ACCUMULATION"


# Per-preset positive fragment. Negative prompts stay uniform so the
# sampler has a consistent notion of what to avoid.
_POSITIVE: Final[dict[MotionPreset, str]] = {
    MotionPreset.PUMP_IT: (
        "explosive upward momentum, green candles stacking, "
        "confident bullish energy, sharp vertical ascent"
    ),
    MotionPreset.DUMP_IT: (
        "sudden downward cascade, red candles stacking, "
        "panic selling, sharp vertical descent"
    ),
    MotionPreset.BULL_RUN: (
        "sustained bullish trend, roaring golden bull, confident rising markets, "
        "optimistic crowd energy"
    ),
    MotionPreset.BEAR_MARKET: (
        "prolonged bearish trend, shadowy bear silhouette, cold winter markets, "
        "cautious restrained atmosphere"
    ),
    MotionPreset.MOON: (
        "rocket ship piercing the atmosphere, lunar horizon, triumphant ascent, "
        "cosmic financial euphoria"
    ),
    MotionPreset.CRASH: (
        "vertical collapse, shattered glass charts, dramatic market implosion, "
        "shock and awe"
    ),
    MotionPreset.RALLY: (
        "decisive bullish reversal, cheering traders, sunrise over the skyline, "
        "recovery in motion"
    ),
    MotionPreset.CORRECTION: (
        "measured pullback, orderly retracement, disciplined retreat, "
        "healthy technical cool-down"
    ),
    MotionPreset.BREAKOUT: (
        "price piercing a long-held ceiling, resistance shattering, "
        "decisive acceleration upward"
    ),
    MotionPreset.BREAKDOWN: (
        "price puncturing a long-held floor, support collapsing, "
        "decisive acceleration downward"
    ),
    MotionPreset.SIDEWAYS: (
        "flat consolidation range, horizontal channel, patient accumulation, "
        "quiet tension"
    ),
    MotionPreset.VOLATILE: (
        "chaotic whipsaw motion, lightning-fast reversals, turbulent storm clouds, "
        "high-amplitude swings"
    ),
    MotionPreset.STEADY_CLIMB: (
        "gentle upward gradient, rolling green hills, patient compounding, "
        "calm optimism"
    ),
    MotionPreset.CAPITULATION: (
        "final exhaustion flush, exhausted traders, bottom formed on high volume, "
        "smoke clearing"
    ),
    MotionPreset.EUPHORIA: (
        "peak blow-off top, golden confetti, ecstatic crowd, "
        "fireworks over a skyline"
    ),
    MotionPreset.ACCUMULATION: (
        "quiet basing pattern, patient whale silhouettes, smart money entering, "
        "pre-dawn calm"
    ),
}

_NEGATIVE: Final[str] = (
    "blurry, low quality, distorted anatomy, watermark, text artifacts, jpeg artifacts, "
    "deformed hands, extra limbs, low contrast, oversaturated, amateur rendering"
)

# Fixed stylistic baseline applied to every prompt - keeps outputs
# coherent across presets without the VPS needing to repeat itself.
_BASELINE: Final[str] = (
    "cinematic photorealistic composition, 4k, dramatic lighting, sharp focus"
)


def build_prompts(
    preset: MotionPreset, style_hint: str | None = None
) -> tuple[str, str]:
    """Return the (positive, negative) prompt pair for a job.

    Args:
        preset: One of the 16 `MotionPreset` values.
        style_hint: Optional free-form addition appended verbatim to the
            positive prompt. Falsy/whitespace-only values are ignored.

    Returns:
        Two-tuple of (positive, negative). Both are non-empty, trimmed.
    """
    body = _POSITIVE[preset]
    parts = [body, _BASELINE]
    if style_hint and style_hint.strip():
        parts.append(style_hint.strip())
    positive = ", ".join(parts)
    return positive, _NEGATIVE


# ---------------------------------------------------------------------------
# Video-mode builder (Wan 2.2 / CogVideoX-2B)
# ---------------------------------------------------------------------------

# Per-preset cinematic positive fragment. These are longer than the
# image-mode variants because video diffusion benefits from explicit
# camera / motion / lighting cues.
_VIDEO_POSITIVE: Final[dict[MotionPreset, str]] = {
    MotionPreset.PUMP_IT: (
        "cinematic rocket launch of glowing green candles erupting from the "
        "ground, explosive upward motion, confetti and sparks, golden-hour "
        "rim lighting, crowd energy, bull-market euphoria"
    ),
    MotionPreset.DUMP_IT: (
        "dramatic waterfall of red candles cascading downward, panic energy, "
        "storm clouds, high-contrast dim red lighting, falling debris, "
        "cinematic slow motion"
    ),
    MotionPreset.BULL_RUN: (
        "golden bull charging through an arena, dust clouds trailing, "
        "dynamic forward motion, wide cinematic framing, warm amber lighting, "
        "epic orchestral atmosphere"
    ),
    MotionPreset.BEAR_MARKET: (
        "massive bear emerging from a dark snowy forest, slow menacing stride, "
        "cold blue-grey tones, heavy fog, somber cinematic mood, moonlight"
    ),
    MotionPreset.MOON: (
        "rocket trailing a parabolic arc toward a full moon, starfield, "
        "long glowing exhaust, deep blue night sky, heroic vertical composition"
    ),
    MotionPreset.CRASH: (
        "shattering glass tower of candles collapsing, debris cascading in "
        "slow motion, red alarm lighting, thriller mood, cinematic shockwave"
    ),
    MotionPreset.RALLY: (
        "sunrise over a skyline as glowing green candles stack upward, "
        "crowd cheering, recovery energy, warm golden light, sweeping camera"
    ),
    MotionPreset.CORRECTION: (
        "measured slow pullback on a clean chart, orderly retracement, "
        "calm disciplined lighting, minimalist studio background"
    ),
    MotionPreset.BREAKOUT: (
        "glowing candle piercing a long held horizontal ceiling line, "
        "shards of energy flying outward, decisive upward acceleration, "
        "neon cyan and gold palette"
    ),
    MotionPreset.BREAKDOWN: (
        "candle puncturing a floor line with cracks radiating outward, "
        "red energy burst, decisive downward drop, high-contrast cinematic"
    ),
    MotionPreset.SIDEWAYS: (
        "long horizontal consolidation channel, calm quiet tension, "
        "soft ambient lighting, patient accumulation atmosphere"
    ),
    MotionPreset.VOLATILE: (
        "chaotic whipsaw lightning across a price chart, turbulent storm, "
        "rapid reversals, dramatic flashing light, handheld camera energy"
    ),
    MotionPreset.STEADY_CLIMB: (
        "gentle upward diagonal of glowing candles over rolling green hills, "
        "calm compounding momentum, soft sunrise light, tranquil optimism"
    ),
    MotionPreset.CAPITULATION: (
        "final exhausted flush, dust and smoke clearing on a battlefield, "
        "one last red candle bottoming out, bleak-to-hopeful transition"
    ),
    MotionPreset.EUPHORIA: (
        "peak blow-off top with golden confetti raining, ecstatic crowd, "
        "fireworks over a glowing skyline, ultra-saturated celebration"
    ),
    MotionPreset.ACCUMULATION: (
        "quiet basing range under pre-dawn twilight, patient whale "
        "silhouettes drifting in ocean, smart-money stillness, cool blue palette"
    ),
}

# Cinematic coda appended to every video positive prompt. Nudges the
# sampler toward consistent framing and avoids the "tiny subject" failure
# mode common with 9:16 outputs.
_VIDEO_CODA: Final[str] = (
    "9:16 vertical composition, cinematic color grading, "
    "volumetric lighting, shallow depth of field, film grain, "
    "24fps, smooth natural motion, subject centered and large in frame"
)

# Video negative prompt - catches the failure modes that are specific to
# video diffusion (static frames, duplicated subjects, watermarks from
# training data, jitter on fast motion).
_VIDEO_NEGATIVE: Final[str] = (
    "low quality, blurry, deformed anatomy, watermark, signature, text overlay, "
    "subtitles, jpeg artifacts, plastic skin, bad hands, extra limbs, "
    "distorted face, duplicate subject, split screen, static image, "
    "still frame, no motion, jittery motion, ghosting, flicker, "
    "oversaturated, letterbox bars"
)


def build_video_prompts(
    preset: MotionPreset,
    token_symbol: str | None = None,
    user_prompt: str | None = None,
) -> tuple[str, str]:
    """Return the (positive, negative) prompt pair for a video job.

    Positive prompt layout:
        <preset cinematic body>, <token hint?>, <user extras?>, <coda>

    Args:
        preset: One of the 16 `MotionPreset` values.
        token_symbol: Optional ticker to hint into the scene. Short
            symbols (<=6 chars) read as brand hints rather than text
            overlays; longer strings are dropped to avoid the model
            painting literal text.
        user_prompt: Optional free-form user addition appended verbatim.

    Returns:
        Two-tuple of (positive, negative). Both non-empty, trimmed.
    """
    body = _VIDEO_POSITIVE[preset]
    parts: list[str] = [body]
    if token_symbol:
        sym = token_symbol.strip().upper()
        if 1 <= len(sym) <= 6 and sym.isalnum():
            parts.append(f"{sym} cryptocurrency brand motif subtly present")
    if user_prompt and user_prompt.strip():
        parts.append(user_prompt.strip())
    parts.append(_VIDEO_CODA)
    return ", ".join(parts), _VIDEO_NEGATIVE
