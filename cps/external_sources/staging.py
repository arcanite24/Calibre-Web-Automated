"""Untrusted download validation and atomic CWA ingest handoff."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath


class StagingValidationError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ValidatedBook:
    path: Path
    relative_path: str
    size: int
    sha256: str
    format: str


class StagingValidator:
    def __init__(
        self,
        *,
        staging_root: str | Path | None = None,
        quarantine_root: str | Path | None = None,
        ingest_root: str | Path | None = None,
        max_total_bytes: int | None = None,
        max_file_bytes: int | None = None,
        max_file_count: int | None = None,
        max_epub_uncompressed_bytes: int | None = None,
        max_epub_ratio: int | None = None,
    ) -> None:
        self.staging_root = Path(staging_root or os.getenv("CWA_EXTERNAL_STAGING_ROOT", "/external-downloads/jobs"))
        self.quarantine_root = Path(
            quarantine_root or os.getenv("CWA_EXTERNAL_QUARANTINE_ROOT", "/external-downloads/quarantine")
        )
        self.ingest_root = Path(ingest_root or os.getenv("CWA_INGEST_ROOT", "/cwa-book-ingest"))
        self.max_total_bytes = max_total_bytes or int(os.getenv("CWA_EXTERNAL_MAX_JOB_BYTES", 250 * 1024 * 1024))
        self.max_file_bytes = max_file_bytes or int(os.getenv("CWA_EXTERNAL_MAX_FILE_BYTES", 200 * 1024 * 1024))
        self.max_file_count = max_file_count or int(os.getenv("CWA_EXTERNAL_MAX_FILE_COUNT", 10))
        self.max_epub_uncompressed_bytes = max_epub_uncompressed_bytes or int(
            os.getenv("CWA_EXTERNAL_MAX_EPUB_UNCOMPRESSED_BYTES", 500 * 1024 * 1024)
        )
        self.max_epub_ratio = max_epub_ratio or int(os.getenv("CWA_EXTERNAL_MAX_EPUB_RATIO", 100))

    @staticmethod
    def validate_job_id(job_id: str) -> str:
        try:
            return str(uuid.UUID(str(job_id)))
        except (ValueError, TypeError, AttributeError) as exc:
            raise StagingValidationError("invalid_job_id", "Invalid acquisition job ID") from exc

    def job_directory(self, job_id: str) -> Path:
        normalized = self.validate_job_id(job_id)
        root = self.staging_root.resolve()
        target = (root / normalized).resolve()
        if target.parent != root:
            raise StagingValidationError("unsafe_path", "Job staging path escaped its configured root")
        return target

    def prepare_job_directory(self, job_id: str) -> Path:
        target = self.job_directory(job_id)
        target.mkdir(parents=True, exist_ok=False)
        return target

    def validate(self, job_id: str, *, expected_format: str = "epub") -> ValidatedBook:
        job_dir = self.job_directory(job_id)
        if not job_dir.is_dir() or job_dir.is_symlink():
            raise StagingValidationError("missing_staging", "Download staging directory is missing")

        files: list[Path] = []
        total_bytes = 0
        for path in job_dir.rglob("*"):
            if path.is_symlink():
                raise StagingValidationError("unsafe_symlink", "Downloaded content contains a symbolic link")
            resolved = path.resolve()
            if job_dir not in resolved.parents:
                raise StagingValidationError("unsafe_path", "Downloaded content escaped the job directory")
            if path.is_dir():
                continue
            if not path.is_file():
                raise StagingValidationError("unsafe_file_type", "Downloaded content contains a special file")
            files.append(path)
            if len(files) > self.max_file_count:
                raise StagingValidationError("too_many_files", "Download contains too many files")
            size = path.stat().st_size
            if size <= 0:
                raise StagingValidationError("empty_file", "Downloaded book is empty")
            if size > self.max_file_bytes:
                raise StagingValidationError("file_too_large", "Downloaded file exceeds the configured size limit")
            total_bytes += size
            if total_bytes > self.max_total_bytes:
                raise StagingValidationError("job_too_large", "Download exceeds the configured job size limit")

        expected_extension = "." + expected_format.casefold().lstrip(".")
        candidates = [path for path in files if path.suffix.casefold() == expected_extension]
        unexpected = [path for path in files if path not in candidates]
        if unexpected:
            raise StagingValidationError("unexpected_files", "Download contains files outside the allowed book format")
        if len(candidates) != 1:
            raise StagingValidationError("unexpected_book_count", "Download must contain exactly one book file")

        book_path = candidates[0]
        if expected_extension == ".epub":
            self._validate_epub(book_path)
        digest = self._sha256(book_path)
        return ValidatedBook(
            path=book_path,
            relative_path=book_path.relative_to(job_dir).as_posix(),
            size=book_path.stat().st_size,
            sha256=digest,
            format=expected_extension.lstrip("."),
        )

    def handoff(self, job_id: str, book: ValidatedBook, *, title: str, source_id: str) -> tuple[Path, Path]:
        normalized_job_id = self.validate_job_id(job_id)
        self.ingest_root.mkdir(parents=True, exist_ok=True)
        safe_stem = self._safe_stem(title)
        final_name = f"{safe_stem}--{normalized_job_id[:8]}.{book.format}"
        final_path = (self.ingest_root / final_name).resolve()
        if final_path.parent != self.ingest_root.resolve():
            raise StagingValidationError("unsafe_ingest_path", "Ingest handoff path escaped its configured root")
        temporary_path = final_path.with_name(final_path.name + ".uploading")
        manifest_path = final_path.with_name(final_path.name + ".cwa.json")
        temporary_manifest = manifest_path.with_name(manifest_path.name + ".uploading")
        if final_path.exists() or manifest_path.exists() or temporary_path.exists():
            raise StagingValidationError("ingest_collision", "An ingest handoff for this job already exists")

        try:
            with book.path.open("rb") as source, temporary_path.open("xb") as destination:
                shutil.copyfileobj(source, destination, length=1024 * 1024)
                destination.flush()
                os.fsync(destination.fileno())
            manifest = {
                "action": "external_acquisition",
                "job_id": normalized_job_id,
                "source_id": source_id,
                "sha256": book.sha256,
            }
            with temporary_manifest.open("x", encoding="utf-8", newline="\n") as handle:
                json.dump(manifest, handle, ensure_ascii=False, separators=(",", ":"))
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary_manifest, manifest_path)
            os.replace(temporary_path, final_path)
            return final_path, manifest_path
        except Exception:
            temporary_path.unlink(missing_ok=True)
            temporary_manifest.unlink(missing_ok=True)
            raise

    def quarantine(self, job_id: str) -> Path:
        source = self.job_directory(job_id)
        self.quarantine_root.mkdir(parents=True, exist_ok=True)
        target = (self.quarantine_root.resolve() / self.validate_job_id(job_id)).resolve()
        if target.parent != self.quarantine_root.resolve():
            raise StagingValidationError("unsafe_quarantine_path", "Quarantine path escaped its configured root")
        if target.exists():
            shutil.rmtree(target)
        os.replace(source, target)
        return target

    def cleanup(self, job_id: str) -> None:
        target = self.job_directory(job_id)
        if target.exists():
            shutil.rmtree(target)

    def _validate_epub(self, path: Path) -> None:
        if not zipfile.is_zipfile(path):
            raise StagingValidationError("invalid_epub", "EPUB is not a valid ZIP container")
        try:
            with zipfile.ZipFile(path) as archive:
                infos = archive.infolist()
                names = {info.filename for info in infos}
                if "mimetype" not in names or "META-INF/container.xml" not in names:
                    raise StagingValidationError("invalid_epub", "EPUB is missing required container files")
                mimetype = archive.read("mimetype")
                if mimetype != b"application/epub+zip":
                    raise StagingValidationError("invalid_epub", "EPUB has an invalid mimetype entry")
                container_info = archive.getinfo("META-INF/container.xml")
                if container_info.file_size > 1024 * 1024:
                    raise StagingValidationError("invalid_epub", "EPUB container metadata is too large")
                container_xml = archive.read(container_info)
                if b"<rootfile" not in container_xml or b"full-path" not in container_xml:
                    raise StagingValidationError("invalid_epub", "EPUB container metadata has no rootfile")

                total_uncompressed = 0
                for info in infos:
                    member = PurePosixPath(info.filename)
                    if member.is_absolute() or ".." in member.parts or "\\" in info.filename:
                        raise StagingValidationError("unsafe_epub_path", "EPUB contains an unsafe member path")
                    mode = info.external_attr >> 16
                    if mode and stat.S_ISLNK(mode):
                        raise StagingValidationError("unsafe_epub_symlink", "EPUB contains a symbolic link")
                    total_uncompressed += info.file_size
                    if total_uncompressed > self.max_epub_uncompressed_bytes:
                        raise StagingValidationError("epub_too_large", "EPUB expands beyond the configured limit")
                    if info.compress_size and info.file_size / info.compress_size > self.max_epub_ratio:
                        raise StagingValidationError("epub_compression_ratio", "EPUB contains an unsafe compression ratio")
        except StagingValidationError:
            raise
        except (OSError, KeyError, zipfile.BadZipFile, RuntimeError) as exc:
            raise StagingValidationError("invalid_epub", "EPUB container could not be read") from exc

    @staticmethod
    def _sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    @staticmethod
    def _safe_stem(title: str) -> str:
        value = re.sub(r"[^\w .()\[\]-]+", "_", title, flags=re.UNICODE)
        value = " ".join(value.split()).strip(" .")
        return (value[:100].rstrip(" .") or "external-book")
