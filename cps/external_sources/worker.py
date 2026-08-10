"""Background acquisition state-machine worker."""

from __future__ import annotations

import os
import threading
from pathlib import Path

from scripts.cwa_db import CWA_DB

from .. import logger
from .exceptions import ExternalSourceError
from .registry import SourceRegistry
from .staging import StagingValidationError, StagingValidator
from .transport import AcquisitionTransport, Aria2Transport, TransportError, TransportStatus


log = logger.create()


class AcquisitionWorker:
    ACTIVE_STATES = {
        "queued",
        "resolving",
        "fetching_metadata",
        "downloading",
        "validating",
        "staged",
        "cancelling",
    }

    def __init__(
        self,
        registry: SourceRegistry,
        transport: AcquisitionTransport,
        validator: StagingValidator,
        *,
        poll_seconds: float = 2.0,
    ) -> None:
        self.registry = registry
        self.transport = transport
        self.validator = validator
        self.poll_seconds = max(0.25, poll_seconds)
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, name="cwa-acquisition-worker", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 10.0) -> None:
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=timeout)

    def process_once(self) -> int:
        db = CWA_DB()
        try:
            jobs = [job for job in db.list_acquisition_jobs(limit=200) if job["state"] in self.ACTIVE_STATES]
        finally:
            db.con.close()
        processed = 0
        for job in reversed(jobs):
            if self._stop_event.is_set():
                break
            self._process_job(job)
            processed += 1
        return processed

    def _run(self) -> None:
        log.info("External acquisition worker started with transport=%s", self.transport.name)
        while not self._stop_event.is_set():
            try:
                self.process_once()
            except Exception:
                log.exception("External acquisition worker loop failed")
            self._stop_event.wait(self.poll_seconds)
        log.info("External acquisition worker stopped")

    def _process_job(self, job: dict) -> None:
        db = CWA_DB()
        try:
            job = db.get_acquisition_job(job["id"])
            if job is None or job["state"] not in self.ACTIVE_STATES:
                return
            if job["state"] == "queued":
                job = db.transition_acquisition_job(job["id"], "resolving")
            if job["state"] == "resolving":
                self._resolve_and_submit(db, job)
            elif job["state"] == "fetching_metadata":
                self._inspect_metadata(db, job)
            elif job["state"] == "downloading":
                self._poll_download(db, job)
            elif job["state"] == "validating":
                self._validate_download(db, job)
            elif job["state"] == "staged":
                self._handoff(db, job)
            elif job["state"] == "cancelling":
                self._cancel(db, job)
        except StagingValidationError as exc:
            self._quarantine_failure(db, job, exc.code, str(exc))
        except TransportError as exc:
            self._fail(db, job, exc.code, str(exc))
        except ExternalSourceError as exc:
            self._fail(db, job, exc.code, str(exc))
        except Exception:
            log.exception("Unexpected acquisition worker failure job=%s state=%s", job.get("id"), job.get("state"))
            self._fail(db, job, "worker_error", "Acquisition worker failed unexpectedly")
        finally:
            db.con.close()

    def _resolve_and_submit(self, db: CWA_DB, job: dict) -> None:
        adapter = self.registry.get(job["source_id"])
        acquisition = adapter.resolve(job["source_item_id"])
        try:
            destination = self.validator.prepare_job_directory(job["id"])
        except FileExistsError:
            destination = self.validator.job_directory(job["id"])
            if any(destination.iterdir()):
                raise StagingValidationError("stale_staging", "Job staging directory is not empty on submission")
        transport_job_id = self.transport.submit(acquisition, destination)
        db.transition_acquisition_job(
            job["id"],
            "fetching_metadata",
            acquisition_type=acquisition.type.value,
            transport_name=self.transport.name,
            transport_job_id=transport_job_id,
            staging_relpath=job["id"],
        )

    def _inspect_metadata(self, db: CWA_DB, job: dict) -> None:
        status = self._status(job)
        if status.state == "error":
            raise TransportError(status.error_code or "transport_error", status.error_message or "Torrent failed")
        if status.state == "cancelled":
            db.transition_acquisition_job(job["id"], "cancelling", cancel_requested=1)
            return
        if not status.metadata_ready:
            db.update_acquisition_progress(
                job["id"],
                progress_percent=0,
                bytes_completed=status.completed_length,
                bytes_total=status.total_length,
            )
            return
        indices = self._select_book_files(status)
        self.transport.select_files(status.job_id, indices)
        db.transition_acquisition_job(job["id"], "downloading", transport_job_id=status.job_id)

    def _poll_download(self, db: CWA_DB, job: dict) -> None:
        status = self._status(job)
        if status.state == "error":
            raise TransportError(status.error_code or "transport_error", status.error_message or "Torrent failed")
        if status.state == "cancelled":
            db.transition_acquisition_job(job["id"], "cancelling", cancel_requested=1)
            return
        if status.state == "complete":
            db.transition_acquisition_job(
                job["id"],
                "validating",
                progress_percent=100,
                bytes_completed=status.completed_length,
                bytes_total=status.total_length,
            )
            return
        db.update_acquisition_progress(
            job["id"],
            progress_percent=status.progress_percent,
            bytes_completed=status.completed_length,
            bytes_total=status.total_length,
        )

    def _validate_download(self, db: CWA_DB, job: dict) -> None:
        expected_format = str((job.get("metadata") or {}).get("formats", ["epub"])[0] or "epub")
        book = self.validator.validate(job["id"], expected_format=expected_format)
        if job.get("transport_job_id"):
            self.transport.cancel(job["transport_job_id"])
        existing = db.find_imported_acquisition_by_sha256(book.sha256, exclude_job_id=job["id"])
        if existing:
            db.transition_acquisition_job(
                job["id"],
                "failed",
                sha256=book.sha256,
                error_code="duplicate_content",
                error_message="This exact file was already imported by another acquisition job",
                final_book_id=existing.get("final_book_id"),
            )
            self.validator.cleanup(job["id"])
            return
        db.transition_acquisition_job(
            job["id"],
            "staged",
            sha256=book.sha256,
            staging_relpath=book.relative_path,
        )

    def _handoff(self, db: CWA_DB, job: dict) -> None:
        expected_format = str((job.get("metadata") or {}).get("formats", ["epub"])[0] or "epub")
        book = self.validator.validate(job["id"], expected_format=expected_format)
        if job.get("sha256") and job["sha256"] != book.sha256:
            raise StagingValidationError("staging_changed", "Validated staging content changed before ingest handoff")
        final_path, _ = self.validator.handoff(
            job["id"], book, title=job["title"], source_id=job["source_id"]
        )
        db.transition_acquisition_job(job["id"], "ingesting", ingest_filename=final_path.name)

    def _cancel(self, db: CWA_DB, job: dict) -> None:
        if job.get("transport_job_id"):
            self.transport.cancel(job["transport_job_id"])
        self.validator.cleanup(job["id"])
        cancelled = db.transition_acquisition_job(job["id"], "cancelled", cancel_requested=1)
        self._log_job_event(db, cancelled, "EXTERNAL_ACQUISITION_CANCELLED")

    def _status(self, job: dict) -> TransportStatus:
        if not job.get("transport_job_id"):
            raise TransportError("missing_transport_job", "Acquisition has no transport job ID")
        return self.transport.status(job["transport_job_id"], self.validator.job_directory(job["id"]))

    def _select_book_files(self, status: TransportStatus) -> tuple[int, ...]:
        max_files = self.validator.max_file_count
        if len(status.files) > max_files:
            raise StagingValidationError("too_many_files", "Torrent metadata contains too many files")
        allowed = [item for item in status.files if Path(item.path).suffix.casefold() == ".epub"]
        unexpected = [item for item in status.files if item not in allowed]
        if unexpected or len(allowed) != 1:
            raise StagingValidationError(
                "unexpected_torrent_files",
                "Torrent must contain exactly one EPUB and no additional files",
            )
        book = allowed[0]
        if book.length <= 0 or book.length > self.validator.max_file_bytes:
            raise StagingValidationError("file_too_large", "Torrent book size is invalid or exceeds the configured limit")
        return (book.index,)

    def _quarantine_failure(self, db: CWA_DB, job: dict, code: str, message: str) -> None:
        try:
            if job.get("transport_job_id"):
                self.transport.cancel(job["transport_job_id"])
            job_dir = self.validator.job_directory(job["id"])
            if job_dir.exists():
                self.validator.quarantine(job["id"])
            latest = db.get_acquisition_job(job["id"])
            if latest and latest["state"] in {"validating", "fetching_metadata", "downloading"}:
                quarantined = db.transition_acquisition_job(
                    job["id"], "quarantined", error_code=code, error_message=message[:500]
                )
                self._log_job_event(db, quarantined, "EXTERNAL_ACQUISITION_QUARANTINED", code)
            else:
                self._fail(db, latest or job, code, message)
        except Exception:
            log.exception("Failed to quarantine acquisition job=%s", job.get("id"))
            self._fail(db, job, code, message)

    def _fail(self, db: CWA_DB, job: dict, code: str, message: str) -> None:
        try:
            latest = db.get_acquisition_job(job["id"])
            if latest and "failed" in db._ACQUISITION_TRANSITIONS.get(latest["state"], set()):
                if latest.get("transport_job_id"):
                    self.transport.cancel(latest["transport_job_id"])
                self.validator.cleanup(job["id"])
                failed = db.transition_acquisition_job(
                    job["id"], "failed", error_code=code, error_message=message[:500]
                )
                self._log_job_event(db, failed, "EXTERNAL_ACQUISITION_FAILED", code)
        except Exception:
            log.exception("Failed to record acquisition failure job=%s", job.get("id"))

    @staticmethod
    def _log_job_event(db: CWA_DB, job: dict, event_type: str, error_code: str | None = None) -> None:
        extra_data = {"job_id": job["id"], "source_id": job["source_id"]}
        if error_code:
            extra_data["error_code"] = error_code
        db.log_activity(
            user_id=job["created_by_user_id"],
            user_name=job["created_by_user_name"],
            event_type=event_type,
            item_title=job["title"],
            extra_data=extra_data,
        )


_worker_lock = threading.Lock()
_worker: AcquisitionWorker | None = None


def start_acquisition_worker(registry: SourceRegistry) -> AcquisitionWorker | None:
    global _worker
    enabled = os.getenv("CWA_EXTERNAL_WORKER_ENABLED", "false").casefold() in {"1", "true", "yes", "on"}
    if not enabled:
        return None
    with _worker_lock:
        if _worker is not None:
            return _worker
        try:
            transport = Aria2Transport()
        except ValueError as exc:
            log.error("External acquisition worker disabled: %s", exc)
            return None
        _worker = AcquisitionWorker(registry, transport, StagingValidator())
        _worker.start()
        return _worker
