from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from cps.external_sources.staging import StagingValidationError, StagingValidator


JOB_ID = "11111111-1111-4111-8111-111111111111"


def write_epub(path: Path, *, unsafe_member: str | None = None) -> None:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        archive.writestr(
            "META-INF/container.xml",
            '<?xml version="1.0"?><container><rootfiles><rootfile full-path="OEBPS/content.opf"/></rootfiles></container>',
        )
        archive.writestr("OEBPS/content.opf", "<package></package>")
        if unsafe_member:
            archive.writestr(unsafe_member, "unsafe")


def validator(tmp_path: Path) -> StagingValidator:
    return StagingValidator(
        staging_root=tmp_path / "jobs",
        quarantine_root=tmp_path / "quarantine",
        ingest_root=tmp_path / "ingest",
        max_epub_ratio=1000,
    )


@pytest.mark.unit
def test_valid_epub_is_hashed_and_handed_off_atomically(tmp_path):
    service = validator(tmp_path)
    job_dir = service.prepare_job_directory(JOB_ID)
    write_epub(job_dir / "book.epub")

    book = service.validate(JOB_ID)
    final_path, manifest_path = service.handoff(
        JOB_ID, book, title="A Book: Unsafe/Name", source_id="example"
    )

    assert book.format == "epub"
    assert len(book.sha256) == 64
    assert final_path.name == "A Book_ Unsafe_Name--11111111.epub"
    assert final_path.read_bytes() == (job_dir / "book.epub").read_bytes()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest == {
        "action": "external_acquisition",
        "job_id": JOB_ID,
        "source_id": "example",
        "sha256": book.sha256,
    }
    assert not list((tmp_path / "ingest").glob("*.uploading"))


@pytest.mark.unit
def test_staging_rejects_unexpected_files(tmp_path):
    service = validator(tmp_path)
    job_dir = service.prepare_job_directory(JOB_ID)
    write_epub(job_dir / "book.epub")
    (job_dir / "payload.exe").write_bytes(b"MZ")

    with pytest.raises(StagingValidationError, match="outside the allowed") as exc:
        service.validate(JOB_ID)
    assert exc.value.code == "unexpected_files"


@pytest.mark.unit
def test_epub_rejects_member_path_traversal(tmp_path):
    service = validator(tmp_path)
    job_dir = service.prepare_job_directory(JOB_ID)
    write_epub(job_dir / "book.epub", unsafe_member="../escape.txt")

    with pytest.raises(StagingValidationError) as exc:
        service.validate(JOB_ID)
    assert exc.value.code == "unsafe_epub_path"


@pytest.mark.unit
def test_staging_rejects_job_path_traversal(tmp_path):
    service = validator(tmp_path)
    with pytest.raises(StagingValidationError) as exc:
        service.job_directory("../../escape")
    assert exc.value.code == "invalid_job_id"


@pytest.mark.unit
def test_quarantine_moves_only_the_job_directory(tmp_path):
    service = validator(tmp_path)
    job_dir = service.prepare_job_directory(JOB_ID)
    write_epub(job_dir / "bad.epub")

    quarantined = service.quarantine(JOB_ID)
    assert quarantined == (tmp_path / "quarantine" / JOB_ID).resolve()
    assert (quarantined / "bad.epub").exists()
    assert not job_dir.exists()
