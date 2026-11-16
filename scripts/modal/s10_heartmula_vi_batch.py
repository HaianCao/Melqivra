"""One bounded unsupported-language HeartMuLa batch for the S10 comparison."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, cast

import modal

LOCAL_ROOT = Path(__file__).resolve().parents[2] if modal.is_local() else None
PRODUCT_ROOT = Path("/opt/melqivra")
if LOCAL_ROOT is not None:
    sys.path.insert(0, str(LOCAL_ROOT))
    sys.path.insert(0, str(LOCAL_ROOT / "src"))
else:
    sys.path.insert(0, str(PRODUCT_ROOT / "src"))

from agent_music.audio_validation import validate_pcm16_wav  # noqa: E402
from agent_music.backends.heartmula import (  # noqa: E402
    HEARTMULA_SOURCE_REVISION,
    HeartLibEngine,
)
from agent_music.domain import JsonObject  # noqa: E402
from agent_music.s05_preflight import (  # noqa: E402
    HEARTMULA_CACHE_KEY,
    HEARTMULA_DIRECT_DEPENDENCIES,
    HEARTMULA_SOURCE_REPOSITORY,
    HEARTMULA_VOLUME_NAME,
    validate_cache,
)
from agent_music.s10_vi_experiment import (  # noqa: E402
    EXPERIMENT_ID as LEGACY_EXPERIMENT_ID,
)
from agent_music.s10_vi_experiment import (  # noqa: E402
    HEARTMULA_EXPERIMENT_BACKEND_ID,
)
from agent_music.s10_vi_experiment import (  # noqa: E402
    experiment_request_checksum as legacy_request_checksum,
)
from agent_music.s10_vi_experiment import (  # noqa: E402
    song_contract_from_json as legacy_song_contract_from_json,
)
from agent_music.s10_vi_experiment import (  # noqa: E402
    validate_experiment_authorization as validate_legacy_authorization,
)
from agent_music.s10_vi_full_song_pilot import (  # noqa: E402
    EXPERIMENT_ID as FULL_SONG_EXPERIMENT_ID,
)
from agent_music.s10_vi_full_song_pilot import (  # noqa: E402
    pilot_request_checksum,
    validate_pilot_authorization,
)
from agent_music.s10_vi_full_song_pilot import (  # noqa: E402
    song_contract_from_json as full_song_contract_from_json,
)

APP_NAME = "melqivra-s10-heartmula-vi-batch"
CACHE_ROOT = Path("/cache")
MODEL_ROOT = CACHE_ROOT / "models" / HEARTMULA_CACHE_KEY
MANIFEST_PATH = MODEL_ROOT / "cache-manifest.json"
RUNS_ROOT = CACHE_ROOT / "runs" / "s10"
SOURCE_ROOT = Path("/opt/heartlib")

volume = modal.Volume.from_name(HEARTMULA_VOLUME_NAME)
image = (
    modal.Image.debian_slim(python_version="3.11")
    .apt_install("ffmpeg", "git", "libsndfile1")
    .pip_install("uv==0.13.7")
    .run_commands(
        f"git clone --filter=blob:none --no-checkout {HEARTMULA_SOURCE_REPOSITORY} {SOURCE_ROOT}",
        f"git -C {SOURCE_ROOT} fetch --depth 1 origin {HEARTMULA_SOURCE_REVISION}",
        f"git -C {SOURCE_ROOT} checkout --detach --force {HEARTMULA_SOURCE_REVISION}",
        "uv pip install --system --index-url https://download.pytorch.org/whl/cu124 "
        "torch==2.6.0 torchaudio==2.6.0 torchvision==0.21.0",
        "uv pip install --system " + " ".join(HEARTMULA_DIRECT_DEPENDENCIES[3:]),
        f"uv pip install --system --no-deps {SOURCE_ROOT}",
    )
    .env(
        {
            "PYTHONPATH": str(PRODUCT_ROOT / "src"),
            "HEARTMULA_MODEL_ROOT": str(MODEL_ROOT),
            "HF_HUB_DISABLE_TELEMETRY": "1",
            "TOKENIZERS_PARALLELISM": "false",
        }
    )
)
if LOCAL_ROOT is not None:
    image = image.add_local_dir(
        str(LOCAL_ROOT / "src" / "agent_music"),
        remote_path=str(PRODUCT_ROOT / "src" / "agent_music"),
        copy=True,
    )

app = modal.App(APP_NAME)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _validate_and_peak_normalize(path: Path, *, duration_seconds: float) -> JsonObject:
    validation = validate_pcm16_wav(path, expected_duration_seconds=duration_seconds)
    if validation.get("passed") is True:
        return validation
    if (
        validation.get("clipped") is True
        and validation.get("silent") is False
        and validation.get("duration_matches") is True
    ):
        normalized = path.with_suffix(".normalized.wav")
        subprocess.run(
            [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-i",
                str(path),
                "-filter:a",
                "volume=0.95",
                "-c:a",
                "pcm_s16le",
                str(normalized),
            ],
            check=True,
            timeout=180,
        )
        normalized.replace(path)
        validation = validate_pcm16_wav(path, expected_duration_seconds=duration_seconds)
        validation["peak_safety_normalized"] = True
    return validation


def _request(request_json: str) -> tuple[str, str, tuple[Any, ...], dict[str, object]]:
    raw = json.loads(request_json)
    if not isinstance(raw, dict):
        raise ValueError("Experiment request must be an object")
    experiment_id = raw.get("experiment_id")
    if raw.get("backend_id") != HEARTMULA_EXPERIMENT_BACKEND_ID:
        raise ValueError("HeartMuLa batch selected a different backend")
    raw_songs = raw.get("songs")
    if not isinstance(raw_songs, list) or not all(isinstance(item, dict) for item in raw_songs):
        raise ValueError("Experiment songs must be an object array")
    songs: tuple[Any, ...]
    if experiment_id == LEGACY_EXPERIMENT_ID:
        songs = tuple(
            legacy_song_contract_from_json(cast(dict[str, object], item)) for item in raw_songs
        )
        checksum = legacy_request_checksum(songs)
        validate_authorization = validate_legacy_authorization
    elif experiment_id == FULL_SONG_EXPERIMENT_ID:
        songs = tuple(
            full_song_contract_from_json(cast(dict[str, object], item)) for item in raw_songs
        )
        checksum = pilot_request_checksum(songs)
        validate_authorization = validate_pilot_authorization
    else:
        raise ValueError("Experiment identity changed")
    if raw.get("request_checksum") != checksum:
        raise ValueError("Experiment request checksum changed")
    authorization = raw.get("authorization")
    if not isinstance(authorization, dict):
        raise ValueError("Experiment authorization must be an object")
    validate_authorization(
        cast(dict[str, object], authorization),
        request_checksum=checksum,
    )
    return str(experiment_id), checksum, songs, cast(dict[str, object], authorization)


@app.function(  # type: ignore[untyped-decorator]
    image=image,
    volumes={str(CACHE_ROOT): volume},
    gpu="T4",
    cpu=4,
    memory=16_384,
    max_containers=1,
    scaledown_window=2,
    timeout=1_800,
)
def run_batch(request_json: str) -> str:
    """Generate exactly one unsupported-language take for each frozen song."""

    experiment_id, checksum, songs, _authorization = _request(request_json)
    volume.reload()
    if not MANIFEST_PATH.is_file():
        raise RuntimeError("HeartMuLa cache manifest is missing")
    recorded_manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    if recorded_manifest.get("verified_hashes") is not True:
        raise RuntimeError("HeartMuLa cache was not checksum-verified")
    validate_cache(MODEL_ROOT, verify_hashes=False)
    backend_run_root = RUNS_ROOT / experiment_id / "heartmula"
    output_root = backend_run_root / checksum
    if output_root.exists():
        raise FileExistsError("HeartMuLa experiment output already exists")
    output_root.mkdir(parents=True)
    started = time.monotonic()
    engine = HeartLibEngine(MODEL_ROOT)
    artifacts: list[dict[str, object]] = []
    try:
        for index, song in enumerate(songs, start=1):
            output_path = output_root / f"song-{index:02d}.wav"
            metrics = engine.generate(
                lyrics=song.lyrics,
                tags=song.prompt,
                output_path=output_path,
                duration_seconds=song.duration_seconds,
                seed=song.heartmula_seed,
                topk=250,
                temperature=1.0,
                cfg_scale=1.5,
            )
            validation = _validate_and_peak_normalize(
                output_path,
                duration_seconds=song.duration_seconds,
            )
            if validation.get("passed") is not True:
                safe_validation = json.dumps(validation, ensure_ascii=True, sort_keys=True)
                raise RuntimeError(
                    f"HeartMuLa song {index} failed audio validation: {safe_validation}"
                )
            artifacts.append(
                {
                    "project_id": str(song.project_id),
                    "contract_checksum": song.contract_checksum,
                    "plan_revision_id": str(song.plan_revision_id),
                    "source_revision_ids": [str(item) for item in song.source_revision_ids],
                    "seed": song.heartmula_seed,
                    "relative_path": output_path.relative_to(CACHE_ROOT).as_posix(),
                    "media_type": "audio/wav",
                    "size_bytes": output_path.stat().st_size,
                    "sha256": _sha256(output_path),
                    "validation": validation,
                    "peak_vram_bytes": metrics.get("peak_vram_bytes"),
                }
            )
        volume.commit()
    except BaseException:
        if output_root.exists() and output_root.parent == backend_run_root:
            shutil.rmtree(output_root)
            volume.commit()
        raise
    return json.dumps(
        {
            "status": "succeeded",
            "experiment_id": experiment_id,
            "backend_id": HEARTMULA_EXPERIMENT_BACKEND_ID,
            "backend_revision": HEARTMULA_SOURCE_REVISION,
            "request_checksum": checksum,
            "duration_seconds": time.monotonic() - started,
            "artifacts": artifacts,
            "environment": {
                "provider": "modal",
                "provider_cli": "1.6.3",
                "gpu": "T4",
                "unsupported_language_experiment": True,
                "peak_safety_normalization": "conditional_0.95_volume",
                "automatic_retry": False,
                "fallback": False,
            },
        },
        ensure_ascii=False,
        sort_keys=True,
    )


@app.local_entrypoint()  # type: ignore[untyped-decorator]
def main(request_file: str) -> str:
    """Keep private creative content in one ignored runtime file."""

    return cast(str, run_batch.remote(Path(request_file).read_text(encoding="utf-8")))
