"""Video-job orchestrator for the MEFAI Home Worker worker.

The VPS job payload names a `motion_preset` plus a handful of render
knobs. This module owns the downstream choreography:

  1. Patch the primary workflow (Wan 2.2 TI2V-5B by default) with the
     per-job positive/negative prompts, seed, resolution, and frame
     count.
  2. Submit to ComfyUI, poll /history, fetch the rendered mp4 bytes,
     and write them to a job-scoped temp path.
  3. If the primary run tripped VRAM or timed out, retry with the
     fallback workflow (CogVideoX-2B by default) - same patch, same
     prompts, same seed, just a smaller model.

Error classification is fuzzy on purpose: ComfyUI reports errors as
free-form strings in history.status_messages. We grep the payload for
the usual OOM / timeout markers so the caller can decide whether to
fall back or give up.

Patch map
=========
Every video workflow JSON carries a `_patch` sidecar dict that maps
the daemon's per-job roles to (node_id, input_name) tuples:

    "_patch": {
        "positive":  ["<node>", "<input>"],
        "negative":  ["<node>", "<input>"],
        "seed":      ["<node>", "<input>"],
        "width":     ["<node>", "<input>"],
        "height":    ["<node>", "<input>"],
        "num_frames":["<node>", "<input>"],
        "fps":       ["<node>", "<input>"],
        "steps":     ["<node>", "<input>"],   # optional
        "cfg":       ["<node>", "<input>"]    # optional
    }

Decoupling role -> node-id this way means we can swap wrappers (Wan,
CogVideoX, LTX, Hunyuan) without touching Python - add a new JSON, set
its `_patch`, and the daemon handles it.
"""

from __future__ import annotations

import asyncio
import copy
import re
import time
from pathlib import Path
from typing import Any

from mefai_worker.comfy import (
    ComfyClient,
    ComfyError,
    extract_output_refs,
    load_workflow_template,
)
from mefai_worker.logging import get_logger

log = get_logger(__name__)

# Markers the upstream wrappers / torch emit when VRAM is the root
# cause. Matched case-insensitively against the joined status messages.
_VRAM_MARKERS: tuple[str, ...] = (
    "out of memory",
    "cuda out of memory",
    "outofmemoryerror",
    "no kernel image is available",
    "cudnn_status_alloc_failed",
    "not enough memory",
    "torch.cuda.outofmemory",
)


class VideoPipelineError(RuntimeError):
    """Any non-recoverable failure from the video pipeline."""


class VRAMError(VideoPipelineError):
    """Primary workflow ran out of VRAM - caller should try the fallback."""


class VideoTimeoutError(VideoPipelineError):
    """ComfyUI did not return a history entry within the job deadline."""


def _patch_map(template: dict[str, Any]) -> dict[str, tuple[str, str]]:
    """Return the `_patch` sidecar as a typed role -> (node, input) dict."""
    raw = template.get("_patch")
    if not isinstance(raw, dict):
        raise ComfyError("workflow template missing `_patch` sidecar")
    out: dict[str, tuple[str, str]] = {}
    for role, spec in raw.items():
        if (
            not isinstance(spec, list)
            or len(spec) != 2
            or not all(isinstance(s, str) for s in spec)
        ):
            raise ComfyError(f"`_patch[{role!r}]` must be [node_id, input_name]")
        out[role] = (spec[0], spec[1])
    return out


def _apply(
    wf: dict[str, Any],
    patch: dict[str, tuple[str, str]],
    role: str,
    value: object,
) -> None:
    """Write `value` into the node named by `patch[role]`.

    Missing roles are silently ignored - the workflow simply does not
    expose that knob (typical for workflows where steps/cfg are baked in).
    """
    target = patch.get(role)
    if target is None:
        return
    node_id, input_name = target
    node = wf.get(node_id)
    if not isinstance(node, dict):
        raise ComfyError(
            f"`_patch[{role!r}]` points at node {node_id!r} which is absent"
        )
    inputs = node.get("inputs")
    if not isinstance(inputs, dict):
        raise ComfyError(f"node {node_id!r} has no `inputs` dict")
    inputs[input_name] = value


def patch_video_workflow(
    template: dict[str, Any],
    *,
    positive: str,
    negative: str,
    seed: int,
    width: int,
    height: int,
    num_frames: int,
    fps: int,
    steps: int | None = None,
    cfg: float | None = None,
    image_filename: str | None = None,
) -> dict[str, Any]:
    """Return a submission-ready deep copy of `template`.

    Strips the `_patch` / `_output_node` sidecars so ComfyUI's /prompt
    endpoint, which expects a plain node-id -> node dict, does not reject
    the payload.

    `image_filename`, when set, targets the `image` role in `_patch` -
    typically a LoadImage node in the I2V workflow. If the template has
    no `image` role (T2V workflows), the value is silently ignored.
    """
    wf = copy.deepcopy(template)
    patch = _patch_map(wf)

    _apply(wf, patch, "positive", positive)
    _apply(wf, patch, "negative", negative)
    _apply(wf, patch, "seed", int(seed))
    _apply(wf, patch, "width", int(width))
    _apply(wf, patch, "height", int(height))
    _apply(wf, patch, "num_frames", int(num_frames))
    _apply(wf, patch, "fps", int(fps))
    if steps is not None:
        _apply(wf, patch, "steps", int(steps))
    if cfg is not None:
        _apply(wf, patch, "cfg", float(cfg))
    if image_filename is not None:
        _apply(wf, patch, "image", image_filename)

    # Strip every underscore-prefixed key. ComfyUI's validate_prompt
    # walks `prompt.items()` and does `prompt[k]["class_type"]` on each;
    # a stray `_notes: "..."` string (or any other metadata sidecar we
    # add later) would crash validation with
    # `TypeError: string indices must be integers`. Treating `_`-prefix
    # as reserved metadata namespace keeps us robust against future
    # sidecars without having to remember to pop each one by name.
    for key in [k for k in wf if isinstance(k, str) and k.startswith("_")]:
        wf.pop(key, None)
    return wf


def classify_comfy_error(exc: BaseException) -> type[VideoPipelineError]:
    """Map a ComfyError (or its cause chain) to a pipeline error type."""
    text = f"{type(exc).__name__}: {exc}".lower()
    for marker in _VRAM_MARKERS:
        if marker in text:
            return VRAMError
    return VideoPipelineError


async def _render(
    comfy: ComfyClient,
    template: dict[str, Any],
    *,
    positive: str,
    negative: str,
    seed: int,
    width: int,
    height: int,
    num_frames: int,
    fps: int,
    steps: int | None,
    cfg: float | None,
    out_path: Path,
    job_id: str,
    variant_index: int,
    model_tag: str,
    timeout_sec: float,
    image_filename: str | None = None,
) -> Path:
    """Submit one workflow, poll, fetch output bytes, write to disk."""
    wf = patch_video_workflow(
        template,
        positive=positive,
        negative=negative,
        seed=seed,
        width=width,
        height=height,
        num_frames=num_frames,
        fps=fps,
        steps=steps,
        cfg=cfg,
        image_filename=image_filename,
    )
    log.info(
        "video.submit",
        job_id=job_id,
        variant=variant_index,
        model=model_tag,
        seed=seed,
        width=width,
        height=height,
        num_frames=num_frames,
        fps=fps,
    )
    try:
        prompt_id = await asyncio.wait_for(comfy.submit(wf), timeout=30.0)
    except TimeoutError as exc:
        raise VideoTimeoutError(
            f"submit timed out for job {job_id} variant {variant_index}"
        ) from exc
    except ComfyError as exc:
        raise classify_comfy_error(exc)(str(exc)) from exc

    try:
        entry = await asyncio.wait_for(
            comfy.wait_for_completion(prompt_id),
            timeout=timeout_sec,
        )
    except TimeoutError as exc:
        raise VideoTimeoutError(
            f"{model_tag} did not finish job {job_id} variant {variant_index}"
            f" within {timeout_sec:.0f}s"
        ) from exc
    except ComfyError as exc:
        raise classify_comfy_error(exc)(str(exc)) from exc

    refs = extract_output_refs(entry)
    # Prefer video-shaped outputs: gifs[] (VHS emits here), then videos[].
    video_refs = [r for r in refs if _looks_like_video(r["filename"])]
    chosen = video_refs[0] if video_refs else (refs[0] if refs else None)
    if chosen is None:
        raise VideoPipelineError(f"no output produced by {model_tag} for job {job_id}")

    data = await comfy.fetch_output(
        filename=chosen["filename"],
        subfolder=chosen["subfolder"],
        folder_type=chosen["type"],
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(data)
    log.info(
        "video.ready",
        job_id=job_id,
        variant=variant_index,
        model=model_tag,
        bytes=len(data),
        path=str(out_path),
    )
    return out_path


_VIDEO_EXT_RE = re.compile(r"\.(mp4|webm|mkv|mov|avi)$", re.IGNORECASE)


def _looks_like_video(filename: str) -> bool:
    return bool(_VIDEO_EXT_RE.search(filename))


async def run_video_job(
    comfy: ComfyClient,
    *,
    primary_template: dict[str, Any],
    fallback_template: dict[str, Any] | None,
    positive: str,
    negative: str,
    seed: int,
    width: int,
    height: int,
    num_frames: int,
    fps: int,
    out_path: Path,
    job_id: str,
    variant_index: int,
    primary_tag: str = "wan22-5b",
    fallback_tag: str = "cogvideox-2b",
    timeout_sec: float = 600.0,
    primary_steps: int | None = None,
    primary_cfg: float | None = None,
    fallback_steps: int | None = None,
    fallback_cfg: float | None = None,
    fallback_num_frames: int | None = None,
    fallback_fps: int | None = None,
    image_filename: str | None = None,
) -> tuple[Path, str]:
    """Render one variant. Returns (output_path, model_tag_used).

    When `image_filename` is set, the primary template is assumed to be
    the I2V workflow. The caller is responsible for disabling the
    fallback (`fallback_template=None`) in that mode - the CogVideoX
    fallback cannot consume an input image.

    Raises:
        VRAMError: If both primary and fallback (when present) hit VRAM.
        VideoTimeoutError: If the chosen path exceeded its deadline.
        VideoPipelineError: For any other unrecoverable failure.
    """
    try:
        path = await _render(
            comfy,
            primary_template,
            positive=positive,
            negative=negative,
            seed=seed,
            width=width,
            height=height,
            num_frames=num_frames,
            fps=fps,
            steps=primary_steps,
            cfg=primary_cfg,
            out_path=out_path,
            job_id=job_id,
            variant_index=variant_index,
            model_tag=primary_tag,
            timeout_sec=timeout_sec,
            image_filename=image_filename,
        )
        return path, primary_tag
    except VRAMError as exc:
        if fallback_template is None:
            raise
        log.warning(
            "video.fallback",
            job_id=job_id,
            variant=variant_index,
            primary=primary_tag,
            fallback=fallback_tag,
            reason=str(exc)[:200],
        )
    except VideoTimeoutError:
        if fallback_template is None:
            raise
        log.warning(
            "video.fallback.timeout",
            job_id=job_id,
            variant=variant_index,
            primary=primary_tag,
            fallback=fallback_tag,
        )

    path = await _render(
        comfy,
        fallback_template,
        positive=positive,
        negative=negative,
        seed=seed,
        width=width,
        height=height,
        num_frames=fallback_num_frames or num_frames,
        fps=fallback_fps or fps,
        steps=fallback_steps,
        cfg=fallback_cfg,
        out_path=out_path,
        job_id=job_id,
        variant_index=variant_index,
        model_tag=fallback_tag,
        timeout_sec=timeout_sec,
    )
    return path, fallback_tag


def load_video_workflow(path: Path) -> dict[str, Any]:
    """Load + validate a video workflow JSON.

    Exists mostly for symmetry with `comfy.load_workflow_template` -
    it additionally asserts that the `_patch` sidecar is present, so
    a missing sidecar surfaces at startup instead of the first job.
    """
    tpl = load_workflow_template(path)
    _patch_map(tpl)  # raises on missing/malformed
    return tpl


def derive_variant_seed(
    base_seed: int, variant_index: int, *, explicit: bool = True
) -> int:
    """Per-variant seed derivation.

    When `explicit` is True (job specified a seed), we offset the base
    by a large prime scaled by the variant index. This keeps repeat
    runs of the same job reproducible, which the VPS relies on when a
    user asks "render me that one again".

    When `explicit` is False (no seed in payload, so we synthesised a
    random one for this run), we additionally fold in the current wall
    clock so two runs of the same payload don't accidentally land on a
    ComfyUI cache hit and return a byte-identical video - a trap we
    walked into on job b38d962c where variant 0 replayed dfc5966c's
    cached output in 493ms.

    Kept in 32-bit signed-int range for ComfyUI compatibility.
    """
    if explicit:
        return (int(base_seed) + variant_index * 0x9E3779B1) & 0x7FFFFFFF
    now_ms = int(time.time_ns() // 1_000_000)
    return (int(base_seed) * 1_000_003 + variant_index * 7_919 + now_ms) & 0x7FFFFFFF
