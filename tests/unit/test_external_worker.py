from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from cps.external_sources.base import SourceAdapter
from cps.external_sources.models import (
    AcquisitionDescriptor,
    AcquisitionType,
    Contributor,
    SearchPage,
    SearchResult,
    SourceDescriptor,
    SourceHealth,
)
from cps.external_sources.registry import SourceRegistry
from cps.external_sources.staging import StagingValidator
from cps.external_sources.transport import AcquisitionTransport, TransportError, TransportFile, TransportStatus
from cps.external_sources.worker import AcquisitionWorker
from scripts import ingest_processor


JOB_ID = "11111111-1111-4111-8111-111111111111"


def write_epub(path: Path) -> None:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        archive.writestr(
            "META-INF/container.xml",
            '<container><rootfiles><rootfile full-path="OEBPS/content.opf"/></rootfiles></container>',
        )
        archive.writestr("OEBPS/content.opf", "<package></package>")


class WorkerSource(SourceAdapter):
    descriptor = SourceDescriptor("worker", "Worker source", "1", ("detail", "magnet"))

    def health_check(self):
        return SourceHealth(True)

    def search(self, request):
        return SearchPage("worker", (), request.page, request.page_size)

    def get_item(self, source_item_id):
        return SearchResult(
            "worker",
            source_item_id,
            f"https://example.test/{source_item_id}",
            "Worker Book",
            contributors=(Contributor("Worker Author"),),
            formats=("epub",),
        )

    def resolve(self, source_item_id):
        return AcquisitionDescriptor(
            AcquisitionType.MAGNET,
            "worker",
            source_item_id,
            "magnet:?xt=urn:btih:0123456789ABCDEF0123456789ABCDEF01234567",
            expected_format="epub",
        )


class FakeTransport(AcquisitionTransport):
    name = "fake"

    def __init__(self):
        self.polls = 0
        self.selected = None
        self.cancelled = []

    def health_check(self):
        return True

    def submit(self, acquisition, destination):
        write_epub(destination / "book.epub")
        return "transport-1"

    def status(self, job_id, destination):
        self.polls += 1
        book = destination / "book.epub"
        size = book.stat().st_size
        if self.polls == 1:
            return TransportStatus(
                job_id,
                "paused",
                size,
                0,
                (TransportFile(1, "book.epub", size, 0, False),),
                metadata_ready=True,
            )
        return TransportStatus(
            job_id,
            "complete",
            size,
            size,
            (TransportFile(1, "book.epub", size, size, True),),
            metadata_ready=True,
        )

    def select_files(self, job_id, file_indices):
        self.selected = (job_id, file_indices)

    def cancel(self, job_id):
        self.cancelled.append(job_id)


def create_worker_job(db):
    return db.create_acquisition_job(
        job_id=JOB_ID,
        user_id=1,
        user_name="admin",
        source_id="worker",
        source_item_id="42",
        adapter_version="1",
        canonical_url="https://example.test/42",
        title="Worker Book",
        authors=["Worker Author"],
        metadata={"formats": ["epub"]},
    )[0]


@pytest.mark.unit
def test_worker_runs_download_validation_and_ingest_handoff(temp_cwa_db, tmp_path, monkeypatch):
    registry = SourceRegistry()
    registry.register(WorkerSource(), enabled=True)
    transport = FakeTransport()
    validator = StagingValidator(
        staging_root=tmp_path / "jobs",
        quarantine_root=tmp_path / "quarantine",
        ingest_root=tmp_path / "ingest",
        max_epub_ratio=1000,
    )
    monkeypatch.setenv("CWA_EXTERNAL_STAGING_ROOT", str(tmp_path / "jobs"))
    job = create_worker_job(temp_cwa_db)
    worker = AcquisitionWorker(registry, transport, validator, poll_seconds=0.01)

    for _ in range(5):
        worker.process_once()

    job = temp_cwa_db.get_acquisition_job(job["id"])
    assert job["state"] == "ingesting"
    assert job["sha256"]
    assert transport.selected == ("transport-1", (1,))
    ingest_path = tmp_path / "ingest" / job["ingest_filename"]
    manifest_path = Path(str(ingest_path) + ".cwa.json")
    assert ingest_path.exists()
    assert manifest_path.exists()

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    class FakeProcessor:
        db = temp_cwa_db
        last_added_book_id = 321

    validated_job, validation_error = ingest_processor._validate_external_acquisition_manifest(
        FakeProcessor(), str(ingest_path), manifest
    )
    assert validation_error is None
    assert validated_job["id"] == JOB_ID

    ingest_processor._finish_external_acquisition(FakeProcessor(), str(ingest_path), str(manifest_path), manifest)
    imported = temp_cwa_db.get_acquisition_job(JOB_ID)
    assert imported["state"] == "imported"
    assert imported["final_book_id"] == 321
    assert not manifest_path.exists()
    assert not (tmp_path / "jobs" / JOB_ID).exists()


@pytest.mark.unit
def test_worker_cleans_transport_failure_before_retry(temp_cwa_db, tmp_path, monkeypatch):
    class ErrorTransport(FakeTransport):
        def status(self, job_id, destination):
            raise TransportError("fixture_transport_error", "Fixture transport failed")

    registry = SourceRegistry()
    registry.register(WorkerSource(), enabled=True)
    transport = ErrorTransport()
    validator = StagingValidator(
        staging_root=tmp_path / "jobs",
        quarantine_root=tmp_path / "quarantine",
        ingest_root=tmp_path / "ingest",
    )
    monkeypatch.setenv("CWA_EXTERNAL_STAGING_ROOT", str(tmp_path / "jobs"))
    create_worker_job(temp_cwa_db)
    worker = AcquisitionWorker(registry, transport, validator, poll_seconds=0.01)

    worker.process_once()
    worker.process_once()

    failed = temp_cwa_db.get_acquisition_job(JOB_ID)
    assert failed["state"] == "failed"
    assert failed["error_code"] == "fixture_transport_error"
    assert transport.cancelled == ["transport-1"]
    assert not (tmp_path / "jobs" / JOB_ID).exists()
