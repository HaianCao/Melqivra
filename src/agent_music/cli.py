"""Command-line entry point."""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import signal
import sys
from dataclasses import asdict
from pathlib import Path

from agent_music.config import HarnessSettings
from agent_music.job_store import build_job_store
from agent_music.runners.colab_cli import (
    ColabCliClient,
    ColabCliCompatibilityError,
    validate_colab_cli_version,
)
from agent_music.runners.modal_cli import (
    ModalCliClient,
    ModalCliCompatibilityError,
    validate_modal_cli_version,
)
from agent_music.scheduler import GpuHarness


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="melqivra")
    subparsers = parser.add_subparsers(dest="command", required=True)

    serve = subparsers.add_parser("serve", help="Run the harness API")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    subparsers.add_parser("worker", help="Run one durable GPU scheduling worker")

    subparsers.add_parser("doctor", help="Validate harness configuration")
    reconcile = subparsers.add_parser(
        "reconcile-artifacts",
        help="Run one bounded PostgreSQL/S3 artifact lifecycle pass",
    )
    reconcile.add_argument("--orphan-cursor")
    backup = subparsers.add_parser(
        "backup-service",
        help="Create one checksummed PostgreSQL/S3 service archive",
    )
    backup.add_argument("--output", required=True, type=Path)
    restore = subparsers.add_parser(
        "restore-service",
        help="Restore one service archive into empty PostgreSQL/S3 targets",
    )
    restore.add_argument("--input", required=True, type=Path)
    evaluation = subparsers.add_parser(
        "evaluation",
        help="Manage immutable benchmark and blinded evaluation evidence",
    )
    from agent_music.evaluation_cli import configure_evaluation_parser

    configure_evaluation_parser(evaluation)
    return parser


async def _doctor(settings: HarnessSettings) -> int:
    settings.validate()
    settings.ensure_directories()
    print(f"runner={settings.runner}")
    print(f"job_store={settings.job_store}")
    print(f"artifact_storage={settings.artifact_storage}")
    print(f"idle_timeout_seconds={settings.idle_timeout_seconds}")
    print(f"job_lease_seconds={settings.job_lease_seconds}")
    print(f"job_heartbeat_seconds={settings.job_heartbeat_seconds}")
    print(f"job_max_attempts={settings.job_max_attempts}")
    print(f"api_auth_mode={settings.api_auth_mode}")
    print(f"api_embedded_worker={settings.api_embedded_worker}")
    print(f"api_max_active_jobs_per_user={settings.api_max_active_jobs_per_user}")
    print(f"api_max_job_payload_bytes={settings.api_max_job_payload_bytes}")
    print(f"api_max_request_body_bytes={settings.api_max_request_body_bytes}")
    print(f"api_max_page_size={settings.api_max_page_size}")
    print(f"api_rate_limit_requests={settings.api_rate_limit_requests}")
    print(f"api_rate_limit_window_seconds={settings.api_rate_limit_window_seconds}")
    print(f"api_sse_poll_seconds={settings.api_sse_poll_seconds}")
    print(f"api_sse_keepalive_seconds={settings.api_sse_keepalive_seconds}")
    print(f"api_sse_batch_size={settings.api_sse_batch_size}")
    print(f"evaluation_telemetry_enabled={settings.evaluation_telemetry_enabled}")
    print(f"planner_configured={bool(settings.planner_base_url)}")
    if settings.planner_model:
        print(f"planner_model={settings.planner_model}")
    print(f"artifact_pending_timeout_seconds={settings.artifact_pending_timeout_seconds}")
    print(f"artifact_corrupt_retention_seconds={settings.artifact_corrupt_retention_seconds}")
    print(f"artifact_orphan_grace_seconds={settings.artifact_orphan_grace_seconds}")
    print(f"artifact_published_retention_seconds={settings.artifact_published_retention_seconds}")
    print(f"artifact_reconcile_batch_limit={settings.artifact_reconcile_batch_limit}")
    print(f"artifact_reconcile_object_page_size={settings.artifact_reconcile_object_page_size}")
    print(f"service_archive_mode={settings.service_archive_mode}")
    print(f"service_archive_timeout_seconds={settings.service_archive_timeout_seconds}")
    print(f"service_archive_max_database_bytes={settings.service_archive_max_database_bytes}")
    print(f"service_archive_max_objects={settings.service_archive_max_objects}")
    print(
        f"service_archive_max_total_object_bytes={settings.service_archive_max_total_object_bytes}"
    )
    print(f"service_archive_object_page_size={settings.service_archive_object_page_size}")
    print(f"max_concurrency={settings.gpu_max_concurrency}")
    if settings.runner == "modal":
        if not settings.modal_runner_file.is_file():
            print(
                f"ERROR: Modal runner file not found: {settings.modal_runner_file}",
                file=sys.stderr,
            )
            return 1
        executable = shutil.which(settings.modal_executable)
        if executable is None:
            print("ERROR: Modal CLI executable not found", file=sys.stderr)
            return 1
        modal_client = ModalCliClient(
            executable=executable,
            app_name=settings.modal_app_name,
            timeout_seconds=settings.modal_command_timeout_seconds,
        )
        version = await modal_client.run(modal_client.version_argv(), check=False)
        if version.returncode != 0:
            print(f"ERROR: {version.stderr}", file=sys.stderr)
            return 1
        try:
            observed_version = validate_modal_cli_version(
                version.stdout,
                settings.modal_cli_version,
            )
        except ModalCliCompatibilityError as error:
            print(f"ERROR: {error}", file=sys.stderr)
            return 1
        token = await modal_client.run(modal_client.token_info_argv(), check=False)
        if token.returncode != 0:
            print("ERROR: Modal authentication is not available", file=sys.stderr)
            return 1
        print(f"modal_cli_version={observed_version}")
    if settings.runner == "colab":
        if not settings.colab_remote_worker_file.is_file():
            print(
                f"ERROR: remote worker file not found: {settings.colab_remote_worker_file}",
                file=sys.stderr,
            )
            return 1
        if (
            settings.colab_cache_manifest_path is not None
            and not settings.colab_cache_manifest_path.is_file()
        ):
            print(
                f"ERROR: Colab cache manifest not found: {settings.colab_cache_manifest_path}",
                file=sys.stderr,
            )
            return 1
        executable = shutil.which(settings.colab_executable)
        if executable is None:
            print("ERROR: Colab CLI executable not found", file=sys.stderr)
            return 1
        colab_client = ColabCliClient(
            executable=executable,
            auth_provider=settings.colab_auth_provider,
            config_path=settings.colab_cli_config,
            timeout_seconds=settings.colab_command_timeout_seconds,
        )
        result = await colab_client.run(colab_client.version_argv(), check=False)
        if result.returncode != 0:
            print(f"ERROR: {result.stderr}", file=sys.stderr)
            return 1
        try:
            observed_version = validate_colab_cli_version(
                result.stdout,
                settings.colab_cli_version,
            )
        except ColabCliCompatibilityError as error:
            print(f"ERROR: {error}", file=sys.stderr)
            return 1
        print(f"colab_cli_version={observed_version}")
    if settings.job_store == "postgres":
        try:
            store = build_job_store(settings)
        except Exception:
            print("ERROR: PostgreSQL job store is unavailable", file=sys.stderr)
            return 1
        store.close()
        print("postgres_job_store=ok")
    if settings.artifact_storage == "s3":
        try:
            from agent_music.artifact_factory import build_artifact_service

            artifacts = build_artifact_service(settings)
        except Exception:
            print("ERROR: PostgreSQL/S3 artifact service is unavailable", file=sys.stderr)
            return 1
        artifacts.close()
        print("s3_artifact_service=ok")
    print("doctor=ok")
    return 0


async def _run_worker(
    settings: HarnessSettings,
    *,
    shutdown_event: asyncio.Event | None = None,
) -> int:
    """Run one scheduler process until a signal or injected shutdown request."""

    harness = GpuHarness(settings)
    stop = shutdown_event or asyncio.Event()
    installed_signals: list[signal.Signals] = []
    loop = asyncio.get_running_loop()
    if shutdown_event is None:
        for signum in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(signum, stop.set)
            except (NotImplementedError, RuntimeError):
                continue
            installed_signals.append(signum)

    try:
        await harness.start()
        print("worker=ready", flush=True)
        await stop.wait()
    finally:
        await harness.close()
        for signum in installed_signals:
            loop.remove_signal_handler(signum)
    return 0


def _reconcile_artifacts(settings: HarnessSettings, *, orphan_cursor: str | None) -> int:
    try:
        from agent_music.artifact_factory import build_artifact_reconciliation_service

        service = build_artifact_reconciliation_service(settings)
        try:
            report = service.reconcile(orphan_cursor=orphan_cursor)
        finally:
            service.close()
    except Exception:
        print("ERROR: Artifact reconciliation failed", file=sys.stderr)
        return 1
    print(json.dumps(asdict(report), ensure_ascii=False, sort_keys=True))
    return 0


def _backup_service(settings: HarnessSettings, *, output: Path) -> int:
    try:
        from agent_music.service_backup_factory import build_service_backup_manager

        manager = build_service_backup_manager(settings)
        try:
            report = manager.create_backup(output)
        finally:
            manager.close()
    except Exception:
        print("ERROR: Service backup failed", file=sys.stderr)
        return 1
    print(json.dumps(asdict(report), ensure_ascii=False, sort_keys=True))
    return 0


def _restore_service(settings: HarnessSettings, *, input_directory: Path) -> int:
    try:
        from agent_music.service_backup_factory import build_service_backup_manager

        manager = build_service_backup_manager(settings)
        try:
            report = manager.restore_backup(input_directory)
        finally:
            manager.close()
    except Exception:
        print("ERROR: Service restore failed", file=sys.stderr)
        return 1
    print(json.dumps(asdict(report), ensure_ascii=False, sort_keys=True))
    return 0


def main() -> None:
    """Run CLI."""

    args = _build_parser().parse_args()
    settings = HarnessSettings.from_env()
    if args.command == "serve":
        import uvicorn

        uvicorn.run(
            "agent_music.api:create_app",
            host=args.host,
            port=args.port,
            reload=False,
            factory=True,
            access_log=False,
        )
        return
    if args.command == "worker":
        try:
            exit_code = asyncio.run(_run_worker(settings))
        except KeyboardInterrupt:
            exit_code = 0
        raise SystemExit(exit_code)
    if args.command == "reconcile-artifacts":
        raise SystemExit(
            _reconcile_artifacts(
                settings,
                orphan_cursor=args.orphan_cursor,
            )
        )
    if args.command == "backup-service":
        raise SystemExit(_backup_service(settings, output=args.output))
    if args.command == "restore-service":
        raise SystemExit(_restore_service(settings, input_directory=args.input))
    if args.command == "evaluation":
        from agent_music.evaluation_cli import run_evaluation_command

        raise SystemExit(run_evaluation_command(settings, args))
    raise SystemExit(asyncio.run(_doctor(settings)))


if __name__ == "__main__":
    main()
