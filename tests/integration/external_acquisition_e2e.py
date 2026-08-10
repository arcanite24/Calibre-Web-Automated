#!/usr/bin/env python3
"""Lawful, self-contained end-to-end fixture for external torrent acquisitions.

This utility deliberately uses a generated EPUB and a tracker reachable only on
the Docker test network.  It never contacts a catalog or imports into a real
Calibre library.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import socket
import struct
import sys
import time
import uuid
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit


def bencode(value):
    if isinstance(value, int):
        return b"i" + str(value).encode("ascii") + b"e"
    if isinstance(value, bytes):
        return str(len(value)).encode("ascii") + b":" + value
    if isinstance(value, str):
        return bencode(value.encode("utf-8"))
    if isinstance(value, list):
        return b"l" + b"".join(bencode(item) for item in value) + b"e"
    if isinstance(value, dict):
        entries = []
        for key in sorted(value, key=lambda item: item.encode("utf-8") if isinstance(item, str) else item):
            entries.extend((bencode(key), bencode(value[key])))
        return b"d" + b"".join(entries) + b"e"
    raise TypeError(f"Cannot bencode {type(value)!r}")


def generate_fixture(output: Path, tracker_url: str) -> None:
    output.mkdir(parents=True, exist_ok=True)
    epub = output / "cwa-external-fixture.epub"
    with zipfile.ZipFile(epub, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        archive.writestr(
            "META-INF/container.xml",
            '<?xml version="1.0"?><container><rootfiles><rootfile '
            'full-path="EPUB/content.opf" media-type="application/oebps-package+xml"/>'
            "</rootfiles></container>",
        )
        archive.writestr(
            "EPUB/content.opf",
            '<?xml version="1.0"?><package version="3.0"><metadata '
            'xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>CWA External Fixture</dc:title>'
            "<dc:language>en</dc:language></metadata></package>",
        )

    payload = epub.read_bytes()
    piece_length = 16 * 1024
    pieces = b"".join(
        hashlib.sha1(payload[offset : offset + piece_length]).digest()
        for offset in range(0, len(payload), piece_length)
    )
    info = {
        "length": len(payload),
        "name": epub.name,
        "piece length": piece_length,
        "pieces": pieces,
    }
    torrent = output / "cwa-external-fixture.torrent"
    torrent.write_bytes(bencode({"announce": tracker_url, "info": info}))
    info_hash = hashlib.sha1(bencode(info)).hexdigest()
    magnet = (
        f"magnet:?xt=urn:btih:{info_hash}&dn={quote(epub.name)}"
        f"&tr={quote(tracker_url, safe='')}"
    )
    (output / "fixture.json").write_text(
        json.dumps({"magnet": magnet, "sha256": hashlib.sha256(payload).hexdigest()}) + "\n",
        encoding="utf-8",
    )


class TrackerHandler(BaseHTTPRequestHandler):
    peers: dict[bytes, tuple[str, int, float]] = {}

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler contract
        if urlsplit(self.path).path != "/announce":
            self.send_error(404)
            return
        query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
        peer_id = (query.get("peer_id") or [self.client_address[0]])[0]
        if isinstance(peer_id, str):
            peer_id = peer_id.encode("latin-1", errors="replace")
        port = int((query.get("port") or ["6881"])[0])
        now = time.monotonic()
        self.peers[peer_id] = (self.client_address[0], port, now)
        self.peers = {key: value for key, value in self.peers.items() if now - value[2] < 300}
        compact = b"".join(
            socket.inet_aton(host) + struct.pack("!H", peer_port)
            for key, (host, peer_port, _) in self.peers.items()
            if key != peer_id
        )
        body = bencode({"interval": 2, "min interval": 1, "peers": compact})
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, _format: str, *args) -> None:
        return


def serve_tracker(port: int) -> None:
    ThreadingHTTPServer(("0.0.0.0", port), TrackerHandler).serve_forever()


def run_worker(fixture: Path, work_root: Path, timeout: float) -> None:
    manifest = json.loads((fixture / "fixture.json").read_text(encoding="utf-8"))
    work_root.mkdir(parents=True, exist_ok=True)
    # CWA_DB_PATH is a directory; CWA_DB appends its fixed cwa.db filename.
    os.environ["CWA_DB_PATH"] = str(work_root)
    os.environ["CWA_EXTERNAL_STAGING_ROOT"] = str(work_root / "jobs")
    os.environ["CWA_EXTERNAL_QUARANTINE_ROOT"] = str(work_root / "quarantine")
    os.environ["CWA_INGEST_ROOT"] = str(work_root / "ingest")
    project_root = Path(__file__).resolve().parents[2]
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))

    from cps.external_sources.base import SourceAdapter
    from cps.external_sources.models import (
        AcquisitionDescriptor,
        AcquisitionType,
        SearchPage,
        SearchRequest,
        SearchResult,
        SourceDescriptor,
        SourceHealth,
    )
    from cps.external_sources.registry import SourceRegistry
    from cps.external_sources.staging import StagingValidator
    from cps.external_sources.transport import Aria2Transport
    from cps.external_sources.worker import AcquisitionWorker
    from scripts.cwa_db import CWA_DB

    class FixtureAdapter(SourceAdapter):
        descriptor = SourceDescriptor("fixture", "Generated fixture", "1", ("search", "acquire"))

        def health_check(self):
            return SourceHealth(True)

        def search(self, request: SearchRequest):
            return SearchPage("fixture", (self.get_item("book"),), request.page, request.page_size, 1)

        def get_item(self, source_item_id: str):
            return SearchResult(
                "fixture",
                source_item_id,
                "https://example.invalid/cwa-fixture",
                "CWA External Fixture",
                formats=("epub",),
            )

        def resolve(self, source_item_id: str):
            return AcquisitionDescriptor(
                AcquisitionType.MAGNET,
                "fixture",
                source_item_id,
                manifest["magnet"],
                expected_format="epub",
            )

    registry = SourceRegistry()
    registry.register(FixtureAdapter(), enabled=True)
    job_id = str(uuid.uuid4())
    db = CWA_DB()
    try:
        db.create_acquisition_job(
            job_id=job_id,
            user_id=1,
            user_name="fixture",
            source_id="fixture",
            source_item_id="book",
            adapter_version="1",
            canonical_url="https://example.invalid/cwa-fixture",
            title="CWA External Fixture",
            authors=[],
            metadata={"formats": ["epub"]},
        )
    finally:
        db.con.close()

    worker = AcquisitionWorker(registry, Aria2Transport(), StagingValidator(), poll_seconds=0.25)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        worker.process_once()
        db = CWA_DB()
        try:
            job = db.get_acquisition_job(job_id)
        finally:
            db.con.close()
        if job["state"] == "ingesting":
            handed_off = work_root / "ingest" / job["ingest_filename"]
            if hashlib.sha256(handed_off.read_bytes()).hexdigest() != manifest["sha256"]:
                raise RuntimeError("Handoff hash did not match the generated fixture")
            if not handed_off.with_name(handed_off.name + ".cwa.json").is_file():
                raise RuntimeError("Ingest sidecar was not created")
            print(json.dumps({"state": job["state"], "sha256_verified": True}))
            return
        if job["state"] in {"failed", "quarantined", "cancelled"}:
            raise RuntimeError(f"Fixture acquisition ended in {job['state']}: {job.get('error_code')}")
        time.sleep(0.25)
    raise TimeoutError("Fixture acquisition did not reach ingest handoff before timeout")


def main() -> None:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)
    generate = subparsers.add_parser("generate")
    generate.add_argument("output", type=Path)
    generate.add_argument("--tracker-url", default="http://cwa-fixture-tracker:6969/announce")
    tracker = subparsers.add_parser("tracker")
    tracker.add_argument("--port", type=int, default=6969)
    run = subparsers.add_parser("run")
    run.add_argument("fixture", type=Path)
    run.add_argument("work_root", type=Path)
    run.add_argument("--timeout", type=float, default=90)
    args = parser.parse_args()
    if args.command == "generate":
        generate_fixture(args.output, args.tracker_url)
    elif args.command == "tracker":
        serve_tracker(args.port)
    else:
        run_worker(args.fixture, args.work_root, args.timeout)


if __name__ == "__main__":
    main()
