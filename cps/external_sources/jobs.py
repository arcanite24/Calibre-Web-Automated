"""Persistent acquisition-job service independent from downloader transport."""

from __future__ import annotations

import uuid

from scripts.cwa_db import CWA_DB

from .registry import SourceRegistry


class AcquisitionJobService:
    def __init__(self, registry: SourceRegistry) -> None:
        self.registry = registry

    @staticmethod
    def _open_db() -> CWA_DB:
        return CWA_DB()

    @staticmethod
    def _close_db(db: CWA_DB) -> None:
        if db.con:
            db.con.close()

    def create(self, *, source_id: str, source_item_id: str, user_id: int, user_name: str) -> tuple[dict, bool]:
        adapter = self.registry.get(source_id)
        item = adapter.get_item(source_item_id)
        metadata = item.to_dict()
        metadata.pop("canonical_url", None)
        db = self._open_db()
        try:
            job, created = db.create_acquisition_job(
                job_id=str(uuid.uuid4()),
                user_id=user_id,
                user_name=user_name,
                source_id=adapter.descriptor.id,
                source_item_id=item.source_item_id,
                adapter_version=adapter.descriptor.version,
                canonical_url=item.canonical_url,
                title=item.title,
                authors=list(item.authors),
                metadata=metadata,
            )
            if created:
                db.log_activity(
                    user_id=user_id,
                    user_name=user_name,
                    event_type="EXTERNAL_ACQUISITION_CREATED",
                    item_title=item.title,
                    extra_data=f"{source_id}:{item.source_item_id}",
                )
            return job, created
        finally:
            self._close_db(db)

    def get(self, job_id: str) -> dict | None:
        db = self._open_db()
        try:
            return db.get_acquisition_job(job_id)
        finally:
            self._close_db(db)

    def list(self, *, user_id: int | None, limit: int = 100) -> list[dict]:
        db = self._open_db()
        try:
            return db.list_acquisition_jobs(user_id=user_id, limit=limit)
        finally:
            self._close_db(db)

    def cancel(self, job_id: str, *, actor_user_id: int, actor_user_name: str) -> dict:
        db = self._open_db()
        try:
            job = db.request_acquisition_cancel(job_id)
            db.log_activity(
                user_id=actor_user_id,
                user_name=actor_user_name,
                event_type="EXTERNAL_ACQUISITION_CANCEL_REQUESTED",
                item_title=job["title"],
                extra_data={"job_id": job_id, "source_id": job["source_id"]},
            )
            return job
        finally:
            self._close_db(db)

    def retry(self, job_id: str, *, actor_user_id: int, actor_user_name: str) -> dict:
        db = self._open_db()
        try:
            job = db.transition_acquisition_job(job_id, "queued")
            db.log_activity(
                user_id=actor_user_id,
                user_name=actor_user_name,
                event_type="EXTERNAL_ACQUISITION_RETRIED",
                item_title=job["title"],
                extra_data={"job_id": job_id, "source_id": job["source_id"]},
            )
            return job
        finally:
            self._close_db(db)
