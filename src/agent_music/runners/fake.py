"""Deterministic no-GPU runner for local development and CI."""

from __future__ import annotations

import array
import asyncio
import hashlib
import math
import struct
import wave
from pathlib import Path
from typing import Any

from agent_music.audio_iteration import (
    AudioEditOperation,
    AudioEditRequest,
    AudioIterationError,
    EditedAudioResult,
    audio_edit_request_checksum,
    edit_request_from_json,
    edit_result_to_json,
)
from agent_music.audio_validation import validate_pcm16_wav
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
            if job.kind == "music.iterate":
                result = await asyncio.to_thread(self._iterate_music, job)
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

    def _iterate_music(self, job: GpuJob) -> dict[str, Any]:
        payload = job.payload.get("iteration_request")
        source_input = job.payload.get("source_input")
        if not isinstance(payload, dict) or not isinstance(source_input, dict):
            raise AudioIterationError("Fake iteration request is unavailable")
        request = edit_request_from_json(payload)
        if request.backend_id != FAKE_STUDIO_DESCRIPTOR.backend_id:
            raise AudioIterationError("Fake runner received another backend")
        if request.backend_revision != FAKE_STUDIO_DESCRIPTOR.source_revision:
            raise AudioIterationError("Fake runner received another backend revision")
        if request.executed_operation.value not in FAKE_STUDIO_DESCRIPTOR.operations:
            raise AudioIterationError("Fake backend does not support the local edit")
        source = self._resolve_input(source_input)
        source_content = source.read_bytes()
        source_digest = hashlib.sha256(source_content).hexdigest()
        if source_digest != request.source.audio_sha256:
            raise AudioIterationError("Staged source audio checksum changed")

        transfer_id = f"fake_{job.id}"
        output_root = (self._transfer_root / transfer_id).resolve()
        if output_root.parent != self._transfer_root:
            raise ValueError("Fake transfer path escaped its configured root")
        output_root.mkdir(parents=True, exist_ok=True)
        output = output_root / "derived.wav"
        self._write_iteration(output, source=source, request=request)
        content = output.read_bytes()
        expected_duration = (
            request.selection.end_seconds
            if request.executed_operation is AudioEditOperation.EXTEND
            else request.source.duration_seconds
        )
        validation = validate_pcm16_wav(
            output,
            expected_duration_seconds=expected_duration,
        )
        duration_value = validation.get("duration_seconds")
        rate_value = validation.get("sample_rate_hz")
        channels_value = validation.get("channels")
        if (
            isinstance(duration_value, bool)
            or not isinstance(duration_value, int | float)
            or isinstance(rate_value, bool)
            or not isinstance(rate_value, int)
            or isinstance(channels_value, bool)
            or not isinstance(channels_value, int)
        ):
            raise AudioIterationError("Fake edited audio metadata is invalid")
        result = EditedAudioResult(
            backend_id=request.backend_id,
            backend_revision=request.backend_revision,
            request_checksum=audio_edit_request_checksum(request),
            take_id="take_derived",
            relative_path=output.name,
            media_type=FAKE_STUDIO_DESCRIPTOR.output_media_type,
            size_bytes=len(content),
            sha256=hashlib.sha256(content).hexdigest(),
            duration_seconds=float(duration_value),
            sample_rate_hz=rate_value,
            channels=channels_value,
            source_sha256_after=hashlib.sha256(source.read_bytes()).hexdigest(),
            validation=validation,
        )
        return {
            "status": "succeeded",
            "result": edit_result_to_json(result),
            "_transfer_id": transfer_id,
            "_environment": {
                "provider": "fake",
                "device": "cpu",
                "synthetic": True,
                "focused_edit": True,
            },
        }

    def _resolve_input(self, payload: dict[str, Any]) -> Path:
        relative = payload.get("relative_path")
        checksum = payload.get("sha256")
        if not isinstance(relative, str) or not isinstance(checksum, str):
            raise AudioIterationError("Staged input metadata is invalid")
        path = (self._transfer_root / relative).resolve()
        if not path.is_relative_to(self._transfer_root) or path == self._transfer_root:
            raise AudioIterationError("Staged input escaped the transfer root")
        if hashlib.sha256(path.read_bytes()).hexdigest() != checksum:
            raise AudioIterationError("Staged input failed integrity verification")
        return path

    @staticmethod
    def _write_iteration(
        output: Path,
        *,
        source: Path,
        request: AudioEditRequest,
    ) -> None:
        with wave.open(str(source), "rb") as source_wav:
            params = source_wav.getparams()
            if params.sampwidth != 2 or params.comptype != "NONE":
                raise AudioIterationError("Fake local editing requires PCM16 WAV")
            source_frames = source_wav.readframes(source_wav.getnframes())
        samples = array.array("h")
        samples.frombytes(source_frames)
        start_frame = round(request.selection.start_seconds * params.framerate)
        end_frame = round(request.selection.end_seconds * params.framerate)
        start_sample = start_frame * params.nchannels
        end_sample = end_frame * params.nchannels
        frequency = 260 + request.seed % 180

        if request.executed_operation is AudioEditOperation.EXTEND:
            append_frames = end_frame - start_frame
            for frame in range(append_frames):
                phase = 2 * math.pi * frequency * frame / params.framerate
                sample = round(6_000 * math.sin(phase))
                samples.extend([sample] * params.nchannels)
        else:
            for sample_index in range(start_sample, end_sample):
                frame = (sample_index - start_sample) // params.nchannels
                channel = sample_index % params.nchannels
                phase = 2 * math.pi * (frequency + channel * 11) * frame / params.framerate
                samples[sample_index] = round(6_000 * math.sin(phase))
        with wave.open(str(output), "wb") as output_wav:
            output_wav.setparams(params)
            output_wav.writeframes(samples.tobytes())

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
