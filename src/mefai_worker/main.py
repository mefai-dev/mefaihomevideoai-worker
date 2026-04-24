"""Asyncio entry point for the MEFAI Home Worker GPU worker daemon.

The loop is intentionally boring:

  1. Claim a job. If none, sleep `claim_backoff_sec` and try again.
  2. Build prompts, patch the workflow, submit to ComfyUI.
  3. Poll /history until completion, fetch the rendered PNG.
  4. Hash it, POST it back to the VPS with metadata.
  5. Clean the per-job temp directory in `finally`.

Any exception inside steps 2-4 is reported via /fail. The loop never
exits on its own - only SIGINT / SIGTERM (or Ctrl-C on Windows) breaks
out. Heartbeat runs in a separate task and its failures are logged but
not raised.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import signal
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

from mefai_worker import __version__, overlay, video
from mefai_worker.client import VpsClient
from mefai_worker.comfy import (
    ComfyClient,
    ComfyError,
    extract_output_refs,
    load_workflow_template,
    patch_workflow,
)
from mefai_worker.heartbeat import Heartbeat
from mefai_worker.images import (
    download_input,
    normalize_input,
    sha256_bytes,
)
from mefai_worker.logging import configure_logging, get_logger
from mefai_worker.prompts import MotionPreset, build_prompts, build_video_prompts
from mefai_worker.settings import Settings, load_settings

log = get_logger(__name__)

WORKFLOW_FILENAME: str = "sdxl_turbo_lightning.json"

# Between variants of the same job, pause briefly so ComfyUI releases VRAM
# and the next submission does not race allocator cleanup.
_VARIANT_COOLDOWN_SEC: float = 2.0

# Upper bound on how many variants the daemon is willing to render in
# one job. Guards against a runaway value landing on the wire.
_MAX_VARIANTS: int = 4


def _worker_root() -> Path:
    """Return the `worker/` directory - resolved relative to this file."""
    return Path(__file__).resolve().parents[2]


def _workflow_path() -> Path:
    """Resolve the legacy SDXL workflow JSON."""
    # worker/src/mefai_worker/main.py -> worker/workflows/<file>
    return _worker_root() / "workflows" / WORKFLOW_FILENAME


def _resolve_workflow(path: str) -> Path:
    """Turn a settings-relative workflow path into an absolute one."""
    p = Path(path)
    return p if p.is_absolute() else _worker_root() / p


def _is_video_job(job: dict[str, Any]) -> bool:
    """Decide whether to run the video pipeline for this job.

    The VPS may or may not set `media_kind` explicitly. Any of
    `media_kind=="video"`, a declared `num_variants`, or a declared
    `duration_sec` is treated as an opt-in to the video path.
    """
    kind = job.get("media_kind")
    return bool(
        (isinstance(kind, str) and kind.lower() == "video")
        or "num_variants" in job
        or "duration_sec" in job
    )


def _load_video_templates(
    settings: Settings,
) -> tuple[
    dict[str, Any] | None,
    dict[str, Any] | None,
    dict[str, Any] | None,
]:
    """Load the primary + fallback + I2V video workflows.

    Any slot may come back None if the JSON is missing or malformed.
    Image jobs still work; video jobs fail at dispatch with a clear
    ComfyError pointing at the bad template. An absent I2V template
    only breaks jobs that carry an input_image_url.
    """
    primary: dict[str, Any] | None = None
    fallback: dict[str, Any] | None = None
    i2v: dict[str, Any] | None = None
    try:
        primary = video.load_video_workflow(
            _resolve_workflow(settings.primary_workflow)
        )
        log.info(
            "video.workflow.loaded",
            role="primary",
            path=settings.primary_workflow,
        )
    except Exception as exc:
        log.warning(
            "video.workflow.missing",
            role="primary",
            path=settings.primary_workflow,
            error=str(exc),
        )
    if settings.fallback_workflow:
        try:
            fallback = video.load_video_workflow(
                _resolve_workflow(settings.fallback_workflow)
            )
            log.info(
                "video.workflow.loaded",
                role="fallback",
                path=settings.fallback_workflow,
            )
        except Exception as exc:
            log.warning(
                "video.workflow.missing",
                role="fallback",
                path=settings.fallback_workflow,
                error=str(exc),
            )
    else:
        log.info(
            "video.workflow.skipped",
            role="fallback",
            reason="disabled_by_settings",
        )
    try:
        i2v = video.load_video_workflow(
            _resolve_workflow(settings.i2v_workflow)
        )
        log.info(
            "video.workflow.loaded",
            role="i2v",
            path=settings.i2v_workflow,
        )
    except Exception as exc:
        log.warning(
            "video.workflow.missing",
            role="i2v",
            path=settings.i2v_workflow,
            error=str(exc),
        )
    return primary, fallback, i2v


def _parse_auth(raw: str) -> tuple[str, str] | None:
    if not raw:
        return None
    user, _, password = raw.partition(":")
    return (user, password)


def _build_job_prompts(job: dict[str, Any]) -> tuple[str, str, MotionPreset | None]:
    """Return (positive, negative, preset) for a job payload.

    The VPS is authoritative for the prompt text. If it ships an explicit
    `prompt` string we use it verbatim and append the motion-preset
    baseline so outputs stay stylistically coherent. If no prompt is
    shipped, we fall back to building one from the preset alone.
    """
    preset_raw = job.get("motion_preset")
    preset: MotionPreset | None
    try:
        preset = MotionPreset(preset_raw) if preset_raw else None
    except ValueError:
        preset = None

    explicit = job.get("prompt")
    symbol = job.get("token_symbol")
    hint_bits: list[str] = []
    if isinstance(symbol, str) and symbol.strip():
        hint_bits.append(f"{symbol.strip()} crypto theme")
    if isinstance(explicit, str) and explicit.strip():
        hint_bits.append(explicit.strip())

    if preset is not None:
        positive, negative = build_prompts(preset, ", ".join(hint_bits) or None)
    elif hint_bits:
        positive, negative = build_prompts(MotionPreset.BULL_RUN, ", ".join(hint_bits))
    else:
        positive, negative = build_prompts(MotionPreset.BULL_RUN)
    return positive, negative, preset


async def _run_video_job(
    job: dict[str, Any],
    *,
    settings: Settings,
    vps: VpsClient,
    comfy: ComfyClient,
    primary_template: dict[str, Any],
    fallback_template: dict[str, Any] | None,
    i2v_template: dict[str, Any] | None,
    heartbeat: Heartbeat,
) -> None:
    """Execute one claimed video job - one or more variants, each a full mp4.

    Per variant: render (with Wan->CogVideoX fallback), overlay token logo,
    upload to the VPS. variant_index 0 is the primary/canonical upload.
    """
    job_id = str(job["job_id"])
    heartbeat.set_job(job_id)
    log.info(
        "job.start.video",
        job_id=job_id,
        motion_preset=job.get("motion_preset"),
        token_symbol=job.get("token_symbol"),
    )

    # --- Resolve job knobs with clamped defaults ---
    raw_variants = job.get("num_variants", 2)
    num_variants = max(1, min(int(raw_variants), _MAX_VARIANTS))
    duration_sec = max(1, int(job.get("duration_sec", 3)))
    fps_val = int(job.get("fps", settings.fps))
    width = int(job.get("width", 480))
    height = int(job.get("height", 832))
    num_frames = max(1, duration_sec * fps_val)

    preset_raw = job.get("motion_preset")
    try:
        preset = MotionPreset(preset_raw) if preset_raw else MotionPreset.BULL_RUN
    except ValueError:
        preset = MotionPreset.BULL_RUN
    token_symbol = (
        job.get("token_symbol") if isinstance(job.get("token_symbol"), str) else None
    )
    user_prompt = job.get("prompt") if isinstance(job.get("prompt"), str) else None
    positive, negative = build_video_prompts(preset, token_symbol, user_prompt)

    base_seed = job.get("seed")
    explicit_seed = isinstance(base_seed, int)
    base_seed_int = (
        base_seed
        if isinstance(base_seed, int)
        else (uuid.uuid4().int & 0x7FFFFFFF)
    )

    tmp_root = Path(settings.temp_dir)
    tmp_root.mkdir(parents=True, exist_ok=True)
    job_start = time.perf_counter()

    with tempfile.TemporaryDirectory(
        prefix=f"videojob-{job_id}-", dir=tmp_root
    ) as _tmp:
        tmp = Path(_tmp)

        # I2V path: if the job carries an input image, fetch it once,
        # normalize to PNG, and upload to ComfyUI's input dir. The
        # returned filename is patched into the LoadImage node for every
        # variant. Fallback to CogVideoX is suppressed - it cannot
        # consume an image input.
        input_image_url = job.get("input_image_url") or job.get("input_url")
        image_filename: str | None = None
        effective_primary = primary_template
        effective_fallback: dict[str, Any] | None = fallback_template
        if isinstance(input_image_url, str) and input_image_url:
            if i2v_template is None:
                raise ComfyError(
                    "job carries input_image_url but i2v workflow "
                    "failed to load at startup"
                )
            src = tmp / f"{job_id}_input.bin"
            await download_input(comfy._client, input_image_url, src)
            normalize_input(src)  # in-place PNG conversion, <=2048px
            image_filename = await comfy.upload_image(
                src, name=f"{job_id}_input.png"
            )
            log.info(
                "video.input_image.ready",
                job_id=job_id,
                filename=image_filename,
                bytes=src.stat().st_size,
            )
            effective_primary = i2v_template
            effective_fallback = None

        for idx in range(num_variants):
            variant_start = time.perf_counter()
            seed = video.derive_variant_seed(
                base_seed_int, idx, explicit=explicit_seed
            )
            raw_path = tmp / f"{job_id}_v{idx}.mp4"

            out_path, model_tag = await video.run_video_job(
                comfy,
                primary_template=effective_primary,
                fallback_template=effective_fallback,
                positive=positive,
                negative=negative,
                seed=seed,
                width=width,
                height=height,
                num_frames=num_frames,
                fps=fps_val,
                out_path=raw_path,
                job_id=job_id,
                variant_index=idx,
                timeout_sec=float(settings.max_job_duration_sec),
                primary_tag=("wan22-5b-i2v" if image_filename else "wan22-5b"),
                image_filename=image_filename,
            )

            # FFmpeg overlay pass. `apply_logo_overlay` writes `_final.mp4`
            # alongside the input and returns the final path.
            final_path = overlay.apply_logo_overlay(
                out_path,
                token_symbol=token_symbol,
                logo_dir=_resolve_workflow(str(settings.logo_dir)),
                crf=settings.output_crf,
                timeout_sec=min(120, settings.max_job_duration_sec),
            )

            # Persist a copy in the durable output dir so crashed uploads
            # can still be recovered from disk.
            keepsake_dir = Path(settings.output_dir)
            keepsake_dir.mkdir(parents=True, exist_ok=True)
            keepsake = keepsake_dir / f"{job_id}_v{idx}.mp4"
            keepsake.write_bytes(final_path.read_bytes())

            data = keepsake.read_bytes()
            sha = sha256_bytes(data)
            variant_ms = int((time.perf_counter() - variant_start) * 1000)

            # Rough peak-VRAM proxy: (8GB - free now). Accurate peak needs
            # a sampled watcher; this is good enough for the VPS heuristic.
            try:
                free_mb = await comfy.vram_free_mb()
            except Exception:
                free_mb = 0
            vram_peak_mb = max(0, 8192 - free_mb) if free_mb else None

            await vps.post_result_variant(
                job_id=job_id,
                variant_index=idx,
                file_name=keepsake.name,
                file_bytes=data,
                file_sha256=sha,
                duration_ms=variant_ms,
                media_kind="video",
                content_type="video/mp4",
                vram_peak_mb=vram_peak_mb,
            )

            log.info(
                "variant.done",
                job_id=job_id,
                variant=idx,
                model=model_tag,
                bytes=len(data),
                sha256=sha,
                duration_ms=variant_ms,
                vram_peak_mb=vram_peak_mb,
            )

            # Let VRAM drain before the next variant.
            if idx + 1 < num_variants:
                await asyncio.sleep(_VARIANT_COOLDOWN_SEC)

    total_ms = int((time.perf_counter() - job_start) * 1000)
    log.info(
        "job.done.video",
        job_id=job_id,
        total_ms=total_ms,
        variants=num_variants,
        preset=(job.get("motion_preset") or preset.value),
    )


async def _run_job(
    job: dict[str, Any],
    *,
    settings: Settings,
    vps: VpsClient,
    comfy: ComfyClient,
    workflow_template: dict[str, Any],
    heartbeat: Heartbeat,
) -> None:
    """Execute one claimed job end to end."""
    job_id = str(job["job_id"])
    heartbeat.set_job(job_id)
    log.info(
        "job.start",
        job_id=job_id,
        motion_preset=job.get("motion_preset"),
        token_symbol=job.get("token_symbol"),
    )

    positive, negative, preset = _build_job_prompts(job)

    width = int(job.get("width", 1024))
    height = int(job.get("height", 1024))
    seed_in = job.get("seed")
    seed = int(seed_in) if isinstance(seed_in, int) else (uuid.uuid4().int & 0x7FFFFFFF)
    steps = int(job["steps"]) if "steps" in job else None
    cfg = float(job["cfg"]) if "cfg" in job else None

    tmp_root = Path(settings.temp_dir)
    tmp_root.mkdir(parents=True, exist_ok=True)
    t_start = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix=f"job-{job_id}-", dir=tmp_root) as _tmp:
        tmp = Path(_tmp)

        # Optional input image (img2img / control). The text2img workflow
        # below does not consume it; keep the fetch so bandwidth errors
        # surface early and future workflows can plug it in.
        input_url = job.get("input_image_url") or job.get("input_url")
        if isinstance(input_url, str) and input_url:
            src = tmp / "input.bin"
            await download_input(comfy._client, input_url, src)
            normalize_input(src)

        workflow = patch_workflow(
            workflow_template,
            positive=positive,
            negative=negative,
            seed=seed,
            width=width,
            height=height,
            steps=steps,
            cfg=cfg,
        )

        prompt_id = await comfy.submit(workflow)
        log.info("job.submitted", job_id=job_id, prompt_id=prompt_id)
        history_entry = await comfy.wait_for_completion(prompt_id)

        refs = extract_output_refs(history_entry)
        if not refs:
            raise ComfyError(f"no output images in history for {prompt_id}")
        ref = refs[0]

        image_bytes = await comfy.fetch_output(
            filename=ref["filename"],
            subfolder=ref["subfolder"],
            folder_type=ref["type"],
        )

        # Persist a copy locally before uploading, so a crashed upload
        # can be diagnosed from disk.
        out_dir = Path(settings.output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"{job_id}.png"
        out_path.write_bytes(image_bytes)

        image_sha = sha256_bytes(image_bytes)
        duration_ms = int((time.perf_counter() - t_start) * 1000)

        await vps.post_result_success(
            job_id=job_id,
            image_path=out_path.name,
            image_bytes=image_bytes,
            image_sha256=image_sha,
            duration_ms=duration_ms,
        )

        log.info(
            "job.done",
            job_id=job_id,
            duration_ms=duration_ms,
            bytes=len(image_bytes),
            sha256=image_sha,
            preset=preset.value if preset else None,
            seed=seed,
            prompt_id=prompt_id,
        )


async def _loop(settings: Settings) -> int:
    """Outer loop: claim, run, sleep, repeat - until shutdown is signalled."""
    stop = asyncio.Event()

    def _request_stop() -> None:
        if not stop.is_set():
            log.info("shutdown.requested")
            stop.set()

    loop = asyncio.get_running_loop()
    # `signal.signal` works on Windows for SIGINT/SIGTERM; add_signal_handler
    # is POSIX-only.
    if sys.platform != "win32":
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, _request_stop)
    else:
        signal.signal(signal.SIGINT, lambda *_: _request_stop())
        # SIGTERM may not be deliverable on some Windows python builds;
        # Ctrl-C still works.
        with contextlib.suppress(AttributeError, ValueError):
            signal.signal(signal.SIGTERM, lambda *_: _request_stop())

    workflow_template = load_workflow_template(_workflow_path())
    (
        primary_video_template,
        fallback_video_template,
        i2v_video_template,
    ) = _load_video_templates(settings)

    async with (
        VpsClient(settings) as vps,
        ComfyClient(
            str(settings.comfy_url),
            auth=_parse_auth(settings.comfy_auth),
        ) as comfy,
    ):
        heartbeat = Heartbeat(
            vps,
            settings.heartbeat_sec,
            queue_capacity=settings.max_concurrent,
            vram_source=comfy,
            version=__version__,
        )
        heartbeat.start()
        log.info(
            "worker.ready",
            worker_id=settings.worker_id,
            version=__version__,
        )
        while not stop.is_set():
            try:
                t_claim = time.perf_counter()
                claim = await vps.claim()
                claim_elapsed = time.perf_counter() - t_claim
            except Exception as exc:
                log.warning("claim.failed", error=str(exc))
                await _sleep_or_stop(stop, settings.claim_backoff_sec)
                continue

            if not claim.has_job or claim.job is None:
                await _sleep_or_stop(stop, settings.claim_backoff_sec)
                continue

            job = claim.job
            job_id = str(job.get("job_id", "<missing>"))
            log.info(
                "job.claimed",
                job_id=job_id,
                claim_sec=round(claim_elapsed, 3),
            )

            job_start = time.perf_counter()
            try:
                if _is_video_job(job):
                    if primary_video_template is None:
                        raise ComfyError(
                            "video job received but primary video workflow "
                            "failed to load at startup"
                        )
                    await _run_video_job(
                        job,
                        settings=settings,
                        vps=vps,
                        comfy=comfy,
                        primary_template=primary_video_template,
                        fallback_template=fallback_video_template,
                        i2v_template=i2v_video_template,
                        heartbeat=heartbeat,
                    )
                else:
                    await _run_job(
                        job,
                        settings=settings,
                        vps=vps,
                        comfy=comfy,
                        workflow_template=workflow_template,
                        heartbeat=heartbeat,
                    )
            except Exception as exc:
                log.exception("job.failed", job_id=job_id)
                duration_ms = int((time.perf_counter() - job_start) * 1000)
                try:
                    await vps.post_result_error(
                        job_id=job_id,
                        duration_ms=duration_ms,
                        reason=f"{type(exc).__name__}: {exc}"[:500],
                    )
                except Exception as report_exc:
                    log.warning(
                        "fail.report_failed",
                        job_id=job_id,
                        error=str(report_exc),
                    )
            finally:
                heartbeat.set_job(None)
        await heartbeat.stop()

    log.info("worker.stopped")
    return 0


async def _sleep_or_stop(stop: asyncio.Event, seconds: float) -> None:
    """Sleep `seconds` or return early if shutdown is signalled."""
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), timeout=seconds)


def _describe_settings(settings: Settings) -> dict[str, Any]:
    """Build a settings summary safe to log - no secrets included."""
    return {
        "worker_id": settings.worker_id,
        "api_base": str(settings.api_base),
        "comfy_url": str(settings.comfy_url),
        "output_dir": str(settings.output_dir),
        "temp_dir": str(settings.temp_dir),
        "max_concurrent": settings.max_concurrent,
        "heartbeat_sec": settings.heartbeat_sec,
        "claim_backoff_sec": settings.claim_backoff_sec,
        "log_level": settings.log_level,
    }


def run() -> int:
    """Synchronous entry point called by `python -m mefai_worker`."""
    try:
        settings = load_settings()
    except Exception as exc:
        # No logging configured yet - emit a terse stderr line and bail.
        print(f"settings error: {exc}", file=sys.stderr)
        return 2

    configure_logging(
        settings.log_level,
        secrets=[settings.worker_token.get_secret_value()],
    )
    settings.ensure_dirs()
    log.info(
        "worker.starting",
        version=__version__,
        config=json.dumps(_describe_settings(settings), sort_keys=True),
    )

    try:
        return asyncio.run(_loop(settings))
    except KeyboardInterrupt:
        log.info("worker.interrupted")
        return 130
