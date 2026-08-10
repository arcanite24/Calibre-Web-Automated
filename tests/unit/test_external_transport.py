from __future__ import annotations

from pathlib import Path

import pytest

from cps.external_sources.models import AcquisitionDescriptor, AcquisitionType
from cps.external_sources.transport import Aria2Transport, TransportError


class FakeRpcResponse:
    def __init__(self, body, status_code=200):
        self.body = body
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError("HTTP error")

    def json(self):
        return self.body


class FakeRpcSession:
    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        result = self.results.pop(0)
        return FakeRpcResponse({"jsonrpc": "2.0", "id": kwargs["json"]["id"], "result": result})


def acquisition():
    return AcquisitionDescriptor(
        AcquisitionType.MAGNET,
        "example",
        "42",
        "magnet:?xt=urn:btih:0123456789ABCDEF0123456789ABCDEF01234567&dn=book",
        expected_format="epub",
    )


@pytest.mark.unit
def test_aria2_submit_authenticates_rpc_and_pauses_after_metadata(tmp_path):
    session = FakeRpcSession(["gid-1"])
    transport = Aria2Transport(rpc_secret="secret", session=session)

    gid = transport.submit(acquisition(), tmp_path)

    assert gid == "gid-1"
    payload = session.calls[0][1]["json"]
    assert payload["method"] == "aria2.addUri"
    assert payload["params"][0] == "token:secret"
    assert payload["params"][2]["pause-metadata"] == "true"
    assert payload["params"][2]["dir"] == tmp_path.resolve().as_posix()


@pytest.mark.unit
def test_aria2_status_follows_metadata_job_and_normalizes_files(tmp_path):
    book_path = (tmp_path / "book.epub").resolve().as_posix()
    session = FakeRpcSession(
        [
            {"status": "complete", "followedBy": ["gid-book"], "files": []},
            {
                "gid": "gid-book",
                "status": "paused",
                "totalLength": "1000",
                "completedLength": "0",
                "files": [{"path": book_path, "length": "1000", "completedLength": "0", "uris": []}],
            },
        ]
    )
    transport = Aria2Transport(rpc_secret="secret", session=session)

    status = transport.status("gid-metadata", tmp_path)

    assert status.job_id == "gid-book"
    assert status.state == "paused"
    assert status.metadata_ready is True
    assert status.files[0].path == "book.epub"
    assert status.files[0].index == 1


@pytest.mark.unit
def test_aria2_rejects_transport_path_outside_staging(tmp_path):
    session = FakeRpcSession(
        [{"status": "paused", "files": [{"path": "/etc/passwd", "length": "10", "completedLength": "0"}]}]
    )
    transport = Aria2Transport(rpc_secret="secret", session=session)

    with pytest.raises(TransportError) as exc:
        transport.status("gid", tmp_path)
    assert exc.value.code == "unsafe_transport_path"


@pytest.mark.unit
def test_aria2_treats_relative_metadata_placeholder_as_not_ready(tmp_path):
    session = FakeRpcSession(
        [
            {
                "gid": "metadata-gid",
                "status": "active",
                "files": [
                    {
                        "path": "[METADATA]book.epub",
                        "length": "100",
                        "completedLength": "50",
                        "selected": "true",
                    }
                ],
            }
        ]
    )
    transport = Aria2Transport(rpc_secret="secret", session=session)

    status = transport.status("metadata-gid", tmp_path)

    assert status.metadata_ready is False
    assert status.files == ()


@pytest.mark.unit
def test_aria2_selects_only_explicit_indices_then_unpauses():
    session = FakeRpcSession(["OK", "OK"])
    transport = Aria2Transport(rpc_secret="secret", session=session)
    transport.select_files("gid", (3, 1, 3))

    methods = [call[1]["json"]["method"] for call in session.calls]
    assert methods == ["aria2.changeOption", "aria2.unpause"]
    assert session.calls[0][1]["json"]["params"][2] == {"select-file": "1,3"}
