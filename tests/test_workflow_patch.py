"""Workflow patching - ensures the per-job fields land in the right nodes."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from mefai_worker.comfy import (
    ComfyError,
    extract_output_refs,
    load_workflow_template,
    patch_workflow,
)


def _template() -> dict[str, object]:
    path = (
        Path(__file__).resolve().parents[1] / "workflows" / "sdxl_turbo_lightning.json"
    )
    return load_workflow_template(path)


def test_template_loads_and_has_expected_nodes() -> None:
    wf = _template()
    for node_id in ("3", "4", "5", "6", "7", "8", "9", "10"):
        assert node_id in wf


def test_patch_populates_prompts_seed_and_resolution() -> None:
    wf = _template()
    patched = patch_workflow(
        wf,
        positive="a bull",
        negative="blurry",
        seed=12345,
        width=768,
        height=512,
        steps=4,
        cfg=1.0,
    )
    assert patched["6"]["inputs"]["text"] == "a bull"
    assert patched["7"]["inputs"]["text"] == "blurry"
    assert patched["3"]["inputs"]["seed"] == 12345
    assert patched["3"]["inputs"]["steps"] == 4
    assert patched["3"]["inputs"]["cfg"] == 1.0
    assert patched["5"]["inputs"]["width"] == 768
    assert patched["5"]["inputs"]["height"] == 512


def test_patch_is_non_destructive() -> None:
    wf = _template()
    original = json.dumps(wf, sort_keys=True)
    patch_workflow(
        wf,
        positive="x",
        negative="y",
        seed=1,
        width=1024,
        height=1024,
    )
    # Template dict must be untouched - patch returns a deep copy.
    assert json.dumps(wf, sort_keys=True) == original


def test_patch_raises_when_nodes_missing() -> None:
    wf = _template()
    broken = copy.deepcopy(wf)
    del broken["6"]
    with pytest.raises(ComfyError, match="missing nodes"):
        patch_workflow(
            broken,
            positive="x",
            negative="y",
            seed=1,
            width=1024,
            height=1024,
        )


def test_extract_output_refs_pulls_filenames() -> None:
    history_entry = {
        "outputs": {
            "9": {
                "images": [
                    {
                        "filename": "mefai_job_00001_.png",
                        "subfolder": "",
                        "type": "output",
                    }
                ]
            }
        }
    }
    refs = extract_output_refs(history_entry)
    assert refs == [
        {
            "filename": "mefai_job_00001_.png",
            "subfolder": "",
            "type": "output",
        }
    ]


def test_extract_output_refs_empty_when_no_outputs() -> None:
    assert extract_output_refs({}) == []
    assert extract_output_refs({"outputs": {}}) == []


def test_extract_output_refs_handles_videos_and_gifs() -> None:
    # VHS_VideoCombine reports under `gifs` even when the container is
    # mp4; a future node may use `videos`. Both shapes must be picked up.
    history_entry = {
        "outputs": {
            "42": {
                "gifs": [
                    {
                        "filename": "mefai_job_00001_.mp4",
                        "subfolder": "",
                        "type": "output",
                    }
                ],
            },
            "43": {
                "videos": [
                    {
                        "filename": "mefai_job_00002_.webm",
                        "subfolder": "sub",
                        "type": "output",
                    }
                ],
            },
        }
    }
    refs = extract_output_refs(history_entry)
    names = sorted(r["filename"] for r in refs)
    assert names == [
        "mefai_job_00001_.mp4",
        "mefai_job_00002_.webm",
    ]
