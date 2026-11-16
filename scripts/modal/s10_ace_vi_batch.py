"""One bounded direct-vocal ACE float32 batch for the S10 comparison."""

from __future__ import annotations

import hashlib
import importlib
import json
import shutil
import site
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, cast

import modal

LOCAL_ROOT = Path(__file__).resolve().parents[2] if modal.is_local() else None
PRODUCT_ROOT = Path("/opt/melqivra/product")
if LOCAL_ROOT is not None:
    sys.path.insert(0, str(LOCAL_ROOT))
    sys.path.insert(0, str(LOCAL_ROOT / "src"))
else:
    sys.path.insert(0, str(PRODUCT_ROOT))
    sys.path.insert(0, "/opt/melqivra")

from agent_music.audio_validation import validate_pcm16_wav  # noqa: E402
from agent_music.s05_ace_probe import (  # noqa: E402
    ACE_FLOAT32_REPOSITORY,
    ACE_FLOAT32_REVISION,
    ACE_UPSTREAM_BASE_REVISION,
)
from agent_music.s10_vi_experiment import (  # noqa: E402
    ACE_EXPERIMENT_BACKEND_ID,
)
from agent_music.s10_vi_experiment import (  # noqa: E402
    EXPERIMENT_ID as LEGACY_EXPERIMENT_ID,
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

APP_NAME = "melqivra-s10-ace-vi-batch"
CACHE_ROOT = Path("/cache")
SOURCE_REVISION = ACE_FLOAT32_REVISION
SOURCE_REPOSITORY = ACE_FLOAT32_REPOSITORY
REMOTE_ROOT = Path("/opt/melqivra")
REMOTE_SOURCE = Path("/opt/ACE-Step-1.5-float32-fix")
CACHE_KEY = f"ace-step-1.5-{ACE_UPSTREAM_BASE_REVISION[:12]}"
RUNS_ROOT = CACHE_ROOT / "runs" / "s10"
VOLUME_NAME = "melqivra-s01-model-cache-dce621408bee"

volume = modal.Volume.from_name(VOLUME_NAME)
image = (
    modal.Image.debian_slim(python_version="3.12")
    .apt_install("ffmpeg", "git", "libsndfile1")
    .pip_install("uv==0.13.7")
    .run_commands(
        f"git clone --filter=blob:none --no-checkout {SOURCE_REPOSITORY} {REMOTE_SOURCE}",
        f"git -C {REMOTE_SOURCE} fetch --depth 1 origin {SOURCE_REVISION}",
        f"git -C {REMOTE_SOURCE} checkout --detach --force {SOURCE_REVISION}",
        f"cd {REMOTE_SOURCE} && uv sync --frozen --python 3.12",
    )
)

if LOCAL_ROOT is not None:
    image = (
        image.add_local_file(
            LOCAL_ROOT / "scripts" / "colab" / "s01_runtime.py",
            str(REMOTE_ROOT / "s01_runtime.py"),
            copy=True,
        )
        .add_local_file(
            LOCAL_ROOT / "scripts" / "colab" / "s01_benchmark.py",
            str(REMOTE_ROOT / "s01_benchmark.py"),
            copy=True,
        )
        .add_local_file(
            LOCAL_ROOT / "docs" / "evidence" / "S01" / "model-registry.json",
            str(REMOTE_ROOT / "model-registry.json"),
            copy=True,
        )
        .add_local_dir(
            str(LOCAL_ROOT / "src" / "agent_music"),
            remote_path=str(PRODUCT_ROOT / "agent_music"),
            copy=True,
        )
    )

app = modal.App(APP_NAME)


def _run(argv: list[str], *, timeout: int) -> subprocess.CompletedProcess[str]:
    completed = subprocess.run(
        argv,
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if completed.returncode != 0:
        tail = (completed.stderr or completed.stdout)[-4000:]
        raise RuntimeError(f"Bounded ACE command failed: {tail}")
    return completed


def _restore_cache() -> Path:
    volume.reload()
    checkpoint_root = REMOTE_SOURCE / "checkpoints"
    if checkpoint_root.is_symlink() or checkpoint_root.is_file():
        checkpoint_root.unlink()
    elif checkpoint_root.exists():
        shutil.rmtree(checkpoint_root)
    checkpoint_root.symlink_to(CACHE_ROOT / CACHE_KEY, target_is_directory=True)
    manifest = Path("/tmp/cache-manifest.json")
    _run(
        [
            str(REMOTE_SOURCE / ".venv" / "bin" / "python"),
            str(REMOTE_ROOT / "s01_runtime.py"),
            "--result",
            "/tmp/restore-result.json",
            "restore-models",
            "--registry",
            str(REMOTE_ROOT / "model-registry.json"),
            "--checkpoint-root",
            str(checkpoint_root),
            "--manifest",
            str(manifest),
            "--persistent-cache-root",
            str(CACHE_ROOT),
        ],
        timeout=300,
    )
    return manifest


def _assert_t4() -> str:
    completed = _run(
        ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
        timeout=30,
    )
    gpu_name = completed.stdout.strip()
    if "T4" not in gpu_name:
        raise RuntimeError(f"Expected Tesla T4, received {gpu_name}")
    return gpu_name


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _request(request_json: str) -> tuple[str, str, tuple[Any, ...], dict[str, object]]:
    raw = json.loads(request_json)
    if not isinstance(raw, dict):
        raise ValueError("Experiment request must be an object")
    experiment_id = raw.get("experiment_id")
    if raw.get("backend_id") != ACE_EXPERIMENT_BACKEND_ID:
        raise ValueError("ACE batch selected a different backend")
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


def _normalize_pcm16(source: Path, destination: Path) -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(source),
            "-c:a",
            "pcm_s16le",
            str(destination),
        ],
        check=True,
        timeout=180,
    )


@app.function(  # type: ignore[untyped-decorator]
    image=image,
    volumes={str(CACHE_ROOT): volume},
    gpu="T4",
    cpu=4,
    memory=24 * 1024,
    max_containers=1,
    scaledown_window=2,
    timeout=700,
)
def run_batch(request_json: str) -> str:
    """Generate five direct Vietnamese vocals with no LM or reference media."""

    experiment_id, checksum, songs, _authorization = _request(request_json)
    gpu_name = _assert_t4()
    _restore_cache()
    benchmark = importlib.import_module("s01_benchmark")
    benchmark.sanitize_runtime_environment()
    benchmark.configure_precision("float32")
    site.addsitedir(str(REMOTE_SOURCE / ".venv" / "lib" / "python3.12" / "site-packages"))
    handler_module = importlib.import_module("acestep.handler")
    inference_module = importlib.import_module("acestep.inference")
    torch = importlib.import_module("torch")
    torch.cuda.empty_cache()
    dit_handler = handler_module.AceStepHandler()
    status, initialized = dit_handler.initialize_service(
        project_root=str(REMOTE_SOURCE),
        config_path="acestep-v15-turbo",
        device="cuda",
        offload_to_cpu=False,
    )
    if not initialized:
        raise RuntimeError(f"ACE DiT initialization failed: {status}")
    observed_precision = benchmark.validate_observed_precision("float32", dit_handler.dtype)
    backend_run_root = RUNS_ROOT / experiment_id / "ace"
    output_root = backend_run_root / checksum
    if output_root.exists():
        raise FileExistsError("ACE experiment output already exists")
    output_root.mkdir(parents=True)
    started = time.monotonic()
    artifacts: list[dict[str, object]] = []
    try:
        for index, song in enumerate(songs, start=1):
            song_root = output_root / f"song-{index:02d}"
            song_root.mkdir()
            torch.cuda.reset_peak_memory_stats()
            params = inference_module.GenerationParams(
                task_type="text2music",
                instruction="Fill the audio semantic mask based on the given conditions:",
                reference_audio=None,
                src_audio=None,
                caption=song.prompt,
                lyrics=song.lyrics,
                instrumental=False,
                vocal_language="vi",
                bpm=song.tempo_bpm,
                duration=song.duration_seconds,
                inference_steps=8,
                shift=3.0,
                guidance_scale=1.0,
                seed=song.ace_seed,
                repainting_start=0.0,
                repainting_end=-1.0,
                audio_cover_strength=1.0,
                enable_normalization=True,
                thinking=True,
                use_cot_metas=True,
                use_cot_caption=True,
                use_cot_language=True,
            )
            config = inference_module.GenerationConfig(
                batch_size=1,
                use_random_seed=False,
                seeds=[song.ace_seed],
                audio_format="wav",
            )
            result = inference_module.generate_music(
                dit_handler,
                None,
                params=params,
                config=config,
                save_dir=str(song_root),
            )
            if not result.success:
                raise RuntimeError(f"ACE song {index} failed: {result.status_message}")
            source_path = benchmark._audio_path(result)
            output_path = output_root / f"song-{index:02d}.wav"
            _normalize_pcm16(source_path, output_path)
            validation = validate_pcm16_wav(
                output_path,
                expected_duration_seconds=song.duration_seconds,
            )
            if validation.get("passed") is not True:
                raise RuntimeError(f"ACE song {index} failed audio validation")
            artifacts.append(
                {
                    "project_id": str(song.project_id),
                    "contract_checksum": song.contract_checksum,
                    "plan_revision_id": str(song.plan_revision_id),
                    "source_revision_ids": [str(item) for item in song.source_revision_ids],
                    "seed": song.ace_seed,
                    "relative_path": output_path.relative_to(CACHE_ROOT).as_posix(),
                    "media_type": "audio/wav",
                    "size_bytes": output_path.stat().st_size,
                    "sha256": _sha256(output_path),
                    "validation": validation,
                    "peak_vram_bytes": int(torch.cuda.max_memory_allocated()),
                }
            )
            shutil.rmtree(song_root)
            del result
            torch.cuda.empty_cache()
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
            "backend_id": ACE_EXPERIMENT_BACKEND_ID,
            "backend_revision": SOURCE_REVISION,
            "request_checksum": checksum,
            "duration_seconds": time.monotonic() - started,
            "artifacts": artifacts,
            "environment": {
                "provider": "modal",
                "provider_cli": "1.6.3",
                "gpu": gpu_name,
                "precision": observed_precision,
                "lm_used": False,
                "reference_media_used": False,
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
