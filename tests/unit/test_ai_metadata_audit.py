# -*- coding: utf-8 -*-
# Calibre-Web Automated – fork of Calibre-Web
# Copyright (C) 2018-2026 Calibre-Web contributors
# Copyright (C) 2024-2026 Calibre-Web Automated contributors
# SPDX-License-Identifier: GPL-3.0-or-later
# See CONTRIBUTORS for full list of authors.

"""Unit tests for the AI metadata audit engine, client extension and CWA_DB
audit helpers. Design contract: AI_METADATA_AUDIT_PLAN.md §5.4, §6, §7, §12."""

import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent.parent / "scripts"))

from cps.ai_metadata_audit import (
    Decision,
    UNTRUSTED_FRAMING,
    apply_args,
    build_select_prompt,
    build_verify_applied_prompt,
    build_verify_prompt,
    core_fields_missing,
    decide,
    metadata_fingerprint,
    provider_records_fingerprint,
    rule_based_audit,
    serialize_provider_records,
    validate_field_updates,
)
from cps.metadata_ai import BookExcerpt, MetadataAIUnavailable, OpenRouterCallError, OpenRouterMetadataClient


@pytest.mark.unit
class TestPrompts:
    def test_verify_prompt_has_untrusted_framing_and_delimiters(self):
        projection = {"title": "Example", "authors": ["Ada"], "description": "", "publisher": "", "tags": [], "series": None, "series_index": 0, "rating": 0, "published_date": "", "identifiers": {}, "languages": []}
        prompt = build_verify_prompt(projection, "some book text")
        assert "UNTRUSTED BOOK CONTENT BEGIN" in prompt
        assert "<<<END>>>" in prompt
        assert UNTRUSTED_FRAMING in prompt
        assert "Example" in prompt
        assert "some book text" in prompt

    def test_select_prompt_embeds_bounded_records(self):
        projection = {"title": "Example", "authors": ["Ada"], "description": "", "publisher": "", "tags": [], "series": None, "series_index": 0, "rating": 0, "published_date": "", "identifiers": {}, "languages": []}
        records = [{"title": "Candidate One", "authors": ["Ada Author"], "description": "x" * 5000, "identifiers": {"isbn": "9783161484100"}}]
        prompt = build_select_prompt(projection, "text", json.dumps(serialize_provider_records(records)))
        assert "Candidate One" in prompt
        # Serialization caps: description truncated to 400
        assert "x" * 5000 not in prompt


@pytest.mark.unit
class TestProjectionAndAudit:
    def test_metadata_fingerprint_is_stable(self):
        projection = {"title": "T", "authors": ["A"], "description": "D", "publisher": "P", "tags": [], "series": None, "series_index": 0, "rating": 0, "published_date": "2001-01-01", "identifiers": {"isbn": "9783161484100"}, "languages": ["eng"]}
        assert metadata_fingerprint(projection) == metadata_fingerprint(dict(projection))

    def test_core_fields_missing(self):
        projection = {"title": "", "authors": [], "description": "", "publisher": "", "published_date": "", "identifiers": {}}
        missing = core_fields_missing(projection)
        assert "title" in missing and "authors" in missing and "identifiers" in missing
        projection["title"] = "T"
        projection["authors"] = ["A"]
        projection["identifiers"] = {"isbn": "9783161484100"}
        assert core_fields_missing(projection) == ["description", "publisher", "published_date"]

    def test_rule_based_audit_flags_placeholders_and_missing(self):
        projection = {"title": "[unknown]", "authors": [], "description": "", "publisher": "", "published_date": "", "identifiers": {}}
        issues = rule_based_audit(projection)
        types = [issue["type"] for issue in issues]
        assert "suspicious" in types and "missing" in types


@pytest.mark.unit
class TestProviderRecords:
    def test_serialization_caps(self):
        records = [{"title": "T" * 500, "authors": ["A"], "description": "D" * 5000, "identifiers": {"isbn": "1"}, "tags": ["t1", "t2"]}]
        serialized = serialize_provider_records(records)
        assert len(serialized) == 1
        assert len(serialized[0]["title"]) <= 300
        assert len(serialized[0]["description"]) <= 400

    def test_fingerprint_changes_with_records(self):
        a = [{"title": "X", "authors": [], "description": "", "publisher": "", "series": None, "series_index": 0, "rating": 0, "publishedDate": "", "identifiers": {}, "tags": [], "languages": [], "confidence_score": 0.9, "match_reason": ""}]
        b = [dict(a[0], title="Y")]
        assert provider_records_fingerprint(a) != provider_records_fingerprint(b)


@pytest.mark.unit
class TestValidation:
    def test_fabricated_title_rejected(self):
        chosen = {"title": "Real Book", "authors": ["Ada Author"], "description": "desc", "publisher": "Press", "publishedDate": "2001-01-01", "rating": 4.5, "tags": ["a"], "identifiers": {"isbn": "9783161484100"}}
        updates = [{"field": "title", "value": "Fabricated Title", "confidence": 1.0, "reason": "injection"}]
        assert validate_field_updates(updates, chosen) == {}

    def test_verbatim_title_accepted(self):
        chosen = {"title": "Real Book", "authors": [], "description": "", "publisher": "", "publishedDate": "", "rating": 0, "tags": [], "identifiers": {}}
        updates = [{"field": "title", "value": "Real Book", "confidence": 0.95, "reason": "ok"}]
        assert validate_field_updates(updates, chosen) == {"title": "Real Book"}

    def test_authors_split_and_matched(self):
        chosen = {"title": "T", "authors": ["Ada Author", "Bob Writer"], "description": "", "publisher": "", "publishedDate": "", "rating": 0, "tags": [], "identifiers": {}}
        updates = [{"field": "authors", "value": "Ada Author & Bob Writer", "confidence": 0.95, "reason": "ok"}]
        assert validate_field_updates(updates, chosen) == {"authors": ["Ada Author", "Bob Writer"]}

    def test_invalid_isbn_rejected(self):
        chosen = {"title": "T", "authors": [], "description": "", "publisher": "", "publishedDate": "", "rating": 0, "tags": [], "identifiers": {"isbn": "9783161484100"}}
        updates = [{"field": "identifiers", "value": "isbn:9783161484101", "confidence": 1.0, "reason": "bad"}]
        assert validate_field_updates(updates, chosen) == {}

    def test_rating_converts_to_calibre_scale(self):
        chosen = {"title": "T", "authors": [], "description": "", "publisher": "", "publishedDate": "", "rating": 4.5, "tags": [], "identifiers": {}}
        updates = [{"field": "rating", "value": 4.5, "confidence": 0.95, "reason": "ok"}]
        assert validate_field_updates(updates, chosen)["rating"] == 9.0

    def test_bad_published_date_rejected(self):
        chosen = {"title": "T", "authors": [], "description": "", "publisher": "", "publishedDate": "", "rating": 0, "tags": [], "identifiers": {}}
        updates = [{"field": "published_date", "value": "not-a-date", "confidence": 0.9, "reason": "bad"}]
        assert validate_field_updates(updates, chosen) == {}


@pytest.mark.unit
class TestDecision:
    PROJECTION = {"title": "T", "authors": ["A"], "description": "", "publisher": "", "tags": [], "series": None, "series_index": 0, "rating": 0, "published_date": "", "identifiers": {}}
    MASKS = {field: True for field in ("title", "authors", "description", "publisher", "tags", "series", "rating", "published_date", "identifiers")}

    def test_below_review_skips(self):
        decision = decide(0.5, True, {"title": "X"}, {"title": 0.99}, "full", self.MASKS, self.PROJECTION, 0.70, 0.90)
        assert decision.action == "skipped"

    def test_mid_band_queues(self):
        decision = decide(0.8, True, {"title": "X"}, {"title": 0.99}, "full", self.MASKS, self.PROJECTION, 0.70, 0.90)
        assert decision.action == "queued"

    def test_ai_veto_queues(self):
        decision = decide(0.95, False, {"title": "X"}, {"title": 0.99}, "full", self.MASKS, self.PROJECTION, 0.70, 0.90)
        assert decision.action == "queued"

    def test_applies_eligible_fields(self):
        decision = decide(0.95, True, {"title": "X", "series": "S"}, {"title": 0.99, "series": 0.5}, "full", self.MASKS, self.PROJECTION, 0.70, 0.90)
        assert decision.action == "applied"
        assert decision.fields_to_apply == {"title": "X"}  # series below per-field threshold

    def test_audit_only_never_writes(self):
        decision = decide(0.95, True, {"title": "X"}, {"title": 0.99}, "audit_only", self.MASKS, self.PROJECTION, 0.70, 0.90)
        assert decision.action == "would_apply"
        assert decision.fields_to_apply == {"title": "X"}

    def test_fill_missing_only_empty_fields(self):
        full_projection = dict(self.PROJECTION, title="Existing Title")
        decision = decide(0.95, True, {"title": "New Title", "publisher": "Press"}, {"title": 0.99, "publisher": 0.99}, "fill_missing", self.MASKS, full_projection, 0.70, 0.90)
        assert decision.action == "applied"
        assert "title" not in decision.fields_to_apply
        assert decision.fields_to_apply == {"publisher": "Press"}

    def test_mask_blocks_field(self):
        masks = dict(self.MASKS, title=False)
        decision = decide(0.95, True, {"title": "X", "publisher": "P"}, {"title": 0.99, "publisher": 0.99}, "full", masks, self.PROJECTION, 0.70, 0.90)
        assert decision.fields_to_apply == {"publisher": "P"}

    def test_pending_review_suppresses(self):
        decision = decide(0.95, True, {"title": "X"}, {"title": 0.99}, "full", self.MASKS, self.PROJECTION, 0.70, 0.90, has_pending_review=True)
        assert decision.action == "skipped_pending"


@pytest.mark.unit
class TestApplyArgs:
    def test_full_field_mapping(self):
        fields = {"title": "T", "authors": ["A", "B"], "description": "D", "publisher": "P", "tags": ["x", "y"], "series": "S", "rating": 9.0, "published_date": "2001-01-01", "identifiers": {"isbn": "9783161484100"}}
        args = apply_args(42, fields, "/lib")
        joined = " ".join(args)
        assert "--library-path /lib" in joined
        assert "--field=title:T" in joined
        assert "--field=authors:A & B" in joined
        assert "--field=comments:D" in joined
        assert "--field=rating:9.0" in joined
        assert "--field=pubdate:2001-01-01" in joined
        assert "identifiers:isbn:9783161484100" in joined


@pytest.mark.unit
class TestAuditDBHelpers:
    def test_atomic_run_claim(self, temp_cwa_db):
        run_id, is_new = temp_cwa_db.audit_claim_run("all", "audit_only", 100, 1, "manual", "tester", "task-1")
        assert is_new and run_id is not None
        second_id, second_new = temp_cwa_db.audit_claim_run("all", "full", 100, 1, "manual", "tester", "task-2")
        assert not second_new and second_id is None

    def test_finish_run_releases_claim(self, temp_cwa_db):
        run_id, _ = temp_cwa_db.audit_claim_run("all", "audit_only", 100, 1, "manual", "tester", "task-1")
        temp_cwa_db.audit_finish_run(run_id, "success")
        run_id2, is_new = temp_cwa_db.audit_claim_run("all", "audit_only", 100, 1, "manual", "tester", "task-2")
        assert is_new and run_id2 is not None and run_id2 != run_id

    def test_heartbeat_and_cursor(self, temp_cwa_db):
        run_id, _ = temp_cwa_db.audit_claim_run("all", "audit_only", 100, 1, "manual", "tester", "task-1")
        temp_cwa_db.audit_heartbeat(run_id, cursor_book_id=55, books_processed=3, issues_found=2)
        run = temp_cwa_db.audit_get_run(run_id)
        assert int(run["cursor_book_id"]) == 55
        assert int(run["books_processed"]) == 3

    def test_stale_reconciliation(self, temp_cwa_db):
        run_id, _ = temp_cwa_db.audit_claim_run("all", "audit_only", 100, 1, "manual", "tester", "task-1")
        # Backdate the heartbeat so the run is stale
        from datetime import datetime, timedelta
        old = (datetime.utcnow() - timedelta(minutes=60)).strftime('%Y-%m-%dT%H:%M:%SZ')
        temp_cwa_db.cur.execute("UPDATE cwa_metadata_audit_runs SET last_heartbeat=? WHERE id=?", (old, int(run_id)))
        temp_cwa_db.con.commit()
        reconciled = temp_cwa_db.audit_reconcile_stale_runs(stale_minutes=30)
        assert reconciled == 1
        run = temp_cwa_db.audit_get_run(run_id)
        assert run["status"] == "failed"

    def test_review_dedupe_unique_pending(self, temp_cwa_db):
        run_id, _ = temp_cwa_db.audit_claim_run("all", "audit_only", 100, 1, "manual", "tester", "task-1")
        assert temp_cwa_db.audit_add_review_item(run_id, 7, "Book", "Author", "abcd1234abcd", "fp", "summary", "[]", 0.8, "[]")
        assert not temp_cwa_db.audit_add_review_item(run_id, 7, "Book", "Author", "abcd1234abcd", "fp", "summary", "[]", 0.8, "[]")

    def test_review_transition_is_atomic(self, temp_cwa_db):
        run_id, _ = temp_cwa_db.audit_claim_run("all", "audit_only", 100, 1, "manual", "tester", "task-1")
        temp_cwa_db.audit_add_review_item(run_id, 9, "Book", "Author", "abcd1234abcd", "fp", "summary", "[]", 0.8, "[]")
        queue_id = temp_cwa_db.audit_review_pending_list(limit=1)[0]["id"]
        assert temp_cwa_db.audit_review_transition(queue_id, "accepted", "admin")
        assert not temp_cwa_db.audit_review_transition(queue_id, "rejected", "admin")

    def test_verdict_cache_roundtrip(self, temp_cwa_db):
        temp_cwa_db.audit_verdict_cache_put("key1", "audit-verify", 1, '{"issues": []}')
        assert temp_cwa_db.audit_verdict_cache_get("key1") == '{"issues": []}'
        assert temp_cwa_db.audit_verdict_cache_get("missing") is None

    def test_findings_roundtrip_with_before_after(self, temp_cwa_db):
        run_id, _ = temp_cwa_db.audit_claim_run("all", "audit_only", 100, 1, "manual", "tester", "task-1")
        temp_cwa_db.audit_add_finding(run_id, 3, "Title", "Author", "low", "abcd1234abcd", '{"issues": []}', 2, "google", 0.9, "applied", '{"title": {"before": "Old", "after": "New"}}')
        findings = temp_cwa_db.audit_findings_for_run(run_id)
        assert len(findings) == 1
        assert findings[0]["book_id"] == 3
        assert "title" in findings[0]["applied_fields"]

    def test_new_settings_present_and_typed(self, temp_cwa_db):
        settings = temp_cwa_db.cwa_settings
        assert settings["ai_metadata_audit_auto_apply_confidence"] == 0.9
        assert settings["ai_metadata_audit_review_confidence"] == 0.7
        assert settings["ai_metadata_audit_batch_size"] == 100
        assert settings["ai_metadata_audit_mode"] == "audit_only"
        assert settings["ai_metadata_audit_include_cover"] == 1


class _FakeResponse:
    def __init__(self, result):
        self._result = result

    def raise_for_status(self):
        return None

    def json(self):
        return {"choices": [{"message": {"content": json.dumps(self._result)}}]}


@pytest.mark.unit
class TestClientComplete:
    def test_privacy_block_on_every_pass(self, monkeypatch):
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
        calls = []

        def fake_post(url, **kwargs):
            calls.append(kwargs)
            return _FakeResponse({"ok": True})

        client = OpenRouterMetadataClient(post=fake_post)
        client.complete("prompt-a", {"type": "object", "properties": {}, "required": []}, 1000,
                        cache_key_extra=("audit-verify", 1, "digest12", "fp"), schema_name="audit_verify", timeout=30)
        client.complete("prompt-b", {"type": "object", "properties": {}, "required": []}, 2000,
                        cache_key_extra=("audit-select", 1, "digest12", "fp", "recfp"), schema_name="audit_select", timeout=30)
        assert len(calls) == 2
        for kwargs in calls:
            payload = kwargs["json"]
            assert payload["provider"] == {"require_parameters": True, "data_collection": "deny", "zdr": True}
            assert payload["zdr"] is True
            assert payload["reasoning"] == {"enabled": False, "exclude": True}
            assert payload["response_format"]["json_schema"]["strict"] is True
            assert payload["temperature"] == 0
        assert calls[0]["json"]["max_tokens"] == 1000
        assert calls[1]["json"]["max_tokens"] == 2000

    def test_cache_key_includes_pass_extra(self, monkeypatch):
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
        calls = []

        def fake_post(url, **kwargs):
            calls.append(kwargs)
            return _FakeResponse({"ok": True})

        client = OpenRouterMetadataClient(post=fake_post)
        client.complete("p", {"type": "object", "properties": {}, "required": []}, 500,
                        cache_key_extra=("pass-a", 1, "d", "fp"), schema_name="s", timeout=30)
        client.complete("p", {"type": "object", "properties": {}, "required": []}, 500,
                        cache_key_extra=("pass-b", 1, "d", "fp"), schema_name="s", timeout=30)
        assert len(calls) == 2  # different pass -> different cache key

    def test_model_override_and_timeout(self, monkeypatch):
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
        calls = []

        def fake_post(url, **kwargs):
            calls.append(kwargs)
            return _FakeResponse({"ok": True})

        client = OpenRouterMetadataClient(post=fake_post)
        client.complete("p", {"type": "object", "properties": {}, "required": []}, 500,
                        cache_key_extra=("pass", 1), schema_name="s", timeout=25,
                        model="acme/audit-model")
        payload = calls[0]["json"]
        assert payload["model"] == "acme/audit-model"
        assert calls[0]["timeout"][1] == 25


@pytest.mark.unit
class TestReviewItemParsing:
    def test_parse_review_items_decodes_json_columns(self):
        from cps.ai_metadata_audit.routes import _parse_review_items

        raw = [
            {
                "id": 1,
                "candidates_json": '[{"title": "Real Book", "authors": ["Ada"]}]',
                "reasons": '["ambiguous"]',
            }
        ]
        parsed = _parse_review_items(raw)
        assert isinstance(parsed[0]["candidates_json"], list)
        assert parsed[0]["candidates_json"][0]["title"] == "Real Book"
        assert parsed[0]["reasons"] == ["ambiguous"]

    def test_parse_review_items_handles_invalid_json(self):
        from cps.ai_metadata_audit.routes import _parse_review_items

        parsed = _parse_review_items([{"id": 1, "candidates_json": "not-json", "reasons": None}])
        assert parsed[0]["candidates_json"] == []
        assert parsed[0]["reasons"] == []


@pytest.mark.unit
class TestWorkerStatusParsing:
    def test_worker_status_surfaces_on_failure(self, monkeypatch, tmp_path):
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
        worker = tmp_path / "fake_worker.py"
        worker.write_text(
            "import json, sys\n"
            "sys.stdout.write(json.dumps({'error': 'HTTPError', 'status': 429, 'retry_after': '2'}))\n"
            "sys.exit(2)\n"
        )
        client = OpenRouterMetadataClient(worker_path=worker)
        with pytest.raises(OpenRouterCallError) as exc_info:
            client.complete("p", {"type": "object", "properties": {}, "required": []}, 500,
                            cache_key_extra=("pass", 1), schema_name="s", timeout=10)
        assert exc_info.value.status_code == 429
        assert exc_info.value.retry_after == "2"
