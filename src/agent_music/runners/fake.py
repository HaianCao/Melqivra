"""Deterministic no-GPU runner for local development and CI."""

from __future__ import annotations

import asyncio
import hashlib
import math
import struct
import wave
from pathlib import Path
from typing import Any

from agent_music.backends.fake_studio import FAKE_STUDIO_DESCRIPTOR
from agent_music.generation import (
    GeneratedTake,
    GenerationBatchResult,
    GenerationContractError,
    request_from_json,
    result_to_json,
    validate_generation_request,
)
from agent_music.models import GpuJob, RunnerState
from agent_music.runners.base import EventCallback, GpuRunner


class FakeRunner(GpuRunner):
    """A runner that enforces and exposes concurrency for tests."""

    def __init__(
        self,
        job_seconds: float = 0.05,
        transfer_root: Path | None = None,
    ) -> None:
        self._job_seconds = job_seconds
        self._transfer_root = (transfer_root or Path("data/transfers")).resolve()
        self._state = RunnerState.STOPPED
        self._session_name: str | None = None
        self._cancelled: set[str] = set()
        self.provision_count = 0
        self.stop_count = 0
        self.cancel_count = 0
        self.active_jobs = 0
        self.max_active_jobs = 0
        self.completed_job_ids: list[str] = []

    @property
    def state(self) -> RunnerState:
        return self._state

    @property
    def session_name(self) -> str | None:
        return self._session_name

    async def ensure_ready(self) -> None:
        if self._state in {RunnerState.READY, RunnerState.BUSY}:
            return
        self._state = RunnerState.STARTING
        await asyncio.sleep(0)
        self.provision_count += 1
        self._session_name = f"fake-session-{self.provision_count}"
        self._state = RunnerState.READY

    async def run(self, job: GpuJob, on_event: EventCallback) -> dict[str, Any]:
        if self._state != RunnerState.READY:
            raise RuntimeError("Fake runner is not ready")
        self._state = RunnerState.BUSY
        self.active_jobs += 1
        self.max_active_jobs = max(self.max_active_jobs, self.active_jobs)
        try:
            await on_event({"type": "stage", "stage": "generating", "progress": 0.1})
            step = max(self._job_seconds / 4, 0.001)
            for index in range(4):
                await asyncio.sleep(step)
                if job.id in self._cancelled:
                    raise asyncio.CancelledError
                await on_event(
                    {
                        "type": "stage",
                        "stage": "generating",
                        "progress": (index + 1) / 4,
                    }
                )
            if job.kind == "music.generate":
                result = await asyncio.to_thread(self._generate_music, job)
                self.completed_job_ids.append(job.id)
                return result
            self.completed_job_ids.append(job.id)
            return {
                "runner": "fake",
                "job_id": job.id,
                "kind": job.kind,
                "payload": job.payload,
            }
        finally:
            self._cancelled.discard(job.id)
            self.active_jobs -= 1
            self._state = RunnerState.READY

    def _generate_music(self, job: GpuJob) -> dict[str, Any]:
        payload = job.payload.get("generation_request")
        if not isinstance(payload, dict):
            raise GenerationContractError("Fake generation request is unavailable")
        request = request_from_json(payload)
        validate_generation_request(FAKE_STUDIO_DESCRIPTOR, request)
        transfer_id = f"fake_{job.id}"
        output_root = (self._transfer_root / transfer_id).resolve()
        if output_root.parent != self._transfer_root:
            raise ValueError("Fake transfer path escaped its configured root")
        output_root.mkdir(parents=True, exist_ok=True)
        generated: list[GeneratedTake] = []
        for index, take in enumerate(request.takes):
            path = output_root / f"{take.take_id}.wav"
            self._write_tone(
                path,
                duration_seconds=request.duration_seconds,
                seed=take.seed,
                variation=index,
            )
            content = path.read_bytes()
            generated.append(
                GeneratedTake(
                    take_id=take.take_id,
                    seed=take.seed,
                    relative_path=path.name,
                    media_type=FAKE_STUDIO_DESCRIPTOR.output_media_type,
                    size_bytes=len(content),
                    sha256=hashlib.sha256(content).hexdigest(),
                    duration_seconds=request.duration_seconds,
                    sample_rate_hz=8_000,
                    channels=1,
                    validation={
                        "passed": True,
                        "silent": False,
                        "clipped": False,
                        "synthetic": True,
                    },
                )
            )
        batch = GenerationBatchResult(
            backend_id=request.backend_id,
            backend_revision=request.backend_revision,
            contract_checksum=request.contract_checksum,
            takes=tuple(generated),
            metrics={"synthetic": True, "take_count": len(generated)},
        )
        return {
            "status": "succeeded",
            "result": result_to_json(batch),
            "_transfer_id": transfer_id,
            "_environment": {
                "provider": "fake",
                "device": "cpu",
                "synthetic": True,
            },
        }

    @staticmethod
    def _write_tone(
        path: Path,
        *,
        duration_seconds: float,
        seed: int,
        variation: int,
    ) -> None:
        sample_rate = 8_000
        frame_count = round(sample_rate * duration_seconds)
        base_frequency = 180 + (seed % 240) + variation * 35
        frames = bytearray()
        for frame in range(frame_count):
            phase = 2 * math.pi * base_frequency * frame / sample_rate
            overtone = 2 * math.pi * (base_frequency * 1.5) * frame / sample_rate
            sample = round(7_000 * math.sin(phase) + 2_000 * math.sin(overtone))
            frames.extend(struct.pack("<h", max(-30_000, min(30_000, sample))))
        with wave.open(str(path), "wb") as output:
            output.setnchannels(1)
            output.setsampwidth(2)
            output.setframerate(sample_rate)
            output.writeframes(frames)

    async def cancel(self, job_id: str) -> None:
        self.cancel_count += 1
        self._cancelled.add(job_id)

    async def stop(self) -> None:
        if self._state == RunnerState.STOPPED:
            return
        self._state = RunnerState.STOPPING
        await asyncio.sleep(0)
        self.stop_count += 1
        self._session_name = None
        self._state = RunnerState.STOPPED
