from __future__ import annotations

import pytest


def create_job(db, job_id="11111111-1111-4111-8111-111111111111"):
    return db.create_acquisition_job(
        job_id=job_id,
        user_id=7,
        user_name="reader",
        source_id="example",
        source_item_id="42",
        adapter_version="1",
        canonical_url="https://example.test/items/42",
        title="Fixture Book",
        authors=["Example Author"],
        metadata={"formats": ["epub"], "private_uri": None},
    )


@pytest.mark.unit
def test_acquisition_job_schema_and_json_round_trip(temp_cwa_db):
    job, created = create_job(temp_cwa_db)

    assert created is True
    assert job["state"] == "queued"
    assert job["authors"] == ["Example Author"]
    assert job["metadata"]["formats"] == ["epub"]
    assert "acquisition_uri" not in job
    assert temp_cwa_db.get_acquisition_job(job["id"])["title"] == "Fixture Book"


@pytest.mark.unit
def test_active_source_item_is_idempotent(temp_cwa_db):
    first, first_created = create_job(temp_cwa_db)
    second, second_created = create_job(temp_cwa_db, "22222222-2222-4222-8222-222222222222")

    assert first_created is True
    assert second_created is False
    assert second["id"] == first["id"]


@pytest.mark.unit
def test_acquisition_state_machine_and_progress(temp_cwa_db):
    job, _ = create_job(temp_cwa_db)
    job = temp_cwa_db.transition_acquisition_job(job["id"], "resolving")
    job = temp_cwa_db.transition_acquisition_job(
        job["id"],
        "fetching_metadata",
        acquisition_type="magnet",
        transport_name="fake",
        transport_job_id="transport-1",
    )
    job = temp_cwa_db.transition_acquisition_job(job["id"], "downloading")
    job = temp_cwa_db.update_acquisition_progress(
        job["id"], progress_percent=35.5, bytes_completed=355, bytes_total=1000
    )

    assert job["state"] == "downloading"
    assert job["progress_percent"] == 35.5
    assert job["bytes_completed"] == 355
    assert job["state_version"] >= 4

    with pytest.raises(ValueError):
        temp_cwa_db.transition_acquisition_job(job["id"], "imported")


@pytest.mark.unit
def test_cancel_and_retry_are_explicit_transitions(temp_cwa_db):
    job, _ = create_job(temp_cwa_db)
    cancelled = temp_cwa_db.request_acquisition_cancel(job["id"])

    assert cancelled["state"] == "cancelled"
    assert cancelled["cancel_requested"] is True
    assert cancelled["completed_at"]

    retried = temp_cwa_db.transition_acquisition_job(job["id"], "queued")
    assert retried["state"] == "queued"
    assert retried["retry_count"] == 1
    assert retried["completed_at"] is None


@pytest.mark.unit
def test_job_visibility_query_filters_by_user(temp_cwa_db):
    create_job(temp_cwa_db)
    own_jobs = temp_cwa_db.list_acquisition_jobs(user_id=7)
    other_jobs = temp_cwa_db.list_acquisition_jobs(user_id=8)

    assert len(own_jobs) == 1
    assert other_jobs == []
