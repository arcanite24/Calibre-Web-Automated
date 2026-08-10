"""Generic acquisition transport contract and hardened aria2 JSON-RPC client."""

from __future__ import annotations

import os
import threading
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

from .models import AcquisitionDescriptor, AcquisitionType


class TransportError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class TransportFile:
    index: int
    path: str
    length: int
    completed_length: int
    selected: bool


@dataclass(frozen=True)
class TransportStatus:
    job_id: str
    state: str
    total_length: int
    completed_length: int
    files: tuple[TransportFile, ...] = ()
    metadata_ready: bool = False
    error_code: str | None = None
    error_message: str | None = None

    @property
    def progress_percent(self) -> float:
        if self.total_length <= 0:
            return 0.0
        return min(100.0, max(0.0, self.completed_length * 100.0 / self.total_length))


class AcquisitionTransport(ABC):
    name: str

    @abstractmethod
    def health_check(self) -> bool:
        raise NotImplementedError

    @abstractmethod
    def submit(self, acquisition: AcquisitionDescriptor, destination: Path) -> str:
        raise NotImplementedError

    @abstractmethod
    def status(self, job_id: str, destination: Path) -> TransportStatus:
        raise NotImplementedError

    @abstractmethod
    def select_files(self, job_id: str, file_indices: tuple[int, ...]) -> None:
        raise NotImplementedError

    @abstractmethod
    def cancel(self, job_id: str) -> None:
        raise NotImplementedError


class Aria2Transport(AcquisitionTransport):
    name = "aria2"

    _STATUS_KEYS = [
        "gid",
        "status",
        "totalLength",
        "completedLength",
        "files",
        "followedBy",
        "errorCode",
        "errorMessage",
        "dir",
        "bittorrent",
    ]

    def __init__(
        self,
        *,
        rpc_url: str | None = None,
        rpc_secret: str | None = None,
        timeout_seconds: float = 10.0,
        session: requests.Session | None = None,
    ) -> None:
        self.rpc_url = rpc_url or os.getenv("ARIA2_RPC_URL", "http://aria2:6800/jsonrpc")
        self.rpc_secret = rpc_secret if rpc_secret is not None else os.getenv("ARIA2_RPC_SECRET", "")
        self.timeout_seconds = timeout_seconds
        self.session = session or requests.Session()
        self._counter = 0
        self._counter_lock = threading.Lock()
        parsed = urlparse(self.rpc_url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("ARIA2_RPC_URL must be an HTTP(S) URL without embedded credentials")
        if not self.rpc_secret:
            raise ValueError("ARIA2_RPC_SECRET is required")

    def health_check(self) -> bool:
        try:
            result = self._call("aria2.getVersion", [])
            return bool(result.get("version"))
        except TransportError:
            return False

    def submit(self, acquisition: AcquisitionDescriptor, destination: Path) -> str:
        if acquisition.type is not AcquisitionType.MAGNET:
            raise TransportError("unsupported_acquisition", "aria2 transport currently accepts magnet acquisitions only")
        if urlparse(acquisition.uri).scheme != "magnet":
            raise TransportError("invalid_acquisition", "Torrent acquisition URI is invalid")
        destination = destination.resolve()
        destination.mkdir(parents=True, exist_ok=True)
        options = {
            "dir": destination.as_posix(),
            "allow-overwrite": "false",
            "auto-file-renaming": "false",
            "file-allocation": "none",
            "follow-torrent": "mem",
            "pause-metadata": "true",
            "bt-save-metadata": "false",
            "seed-time": os.getenv("CWA_EXTERNAL_SEED_TIME", "0"),
            "max-upload-limit": os.getenv("CWA_EXTERNAL_MAX_UPLOAD", "0"),
        }
        result = self._call("aria2.addUri", [[acquisition.uri], options])
        if not isinstance(result, str) or not result:
            raise TransportError("transport_submit_failed", "aria2 did not return a transport job ID")
        return result

    def status(self, job_id: str, destination: Path) -> TransportStatus:
        raw = self._tell_status(job_id)
        followed_by = raw.get("followedBy") or []
        effective_job_id = str(followed_by[-1]) if followed_by else job_id
        if effective_job_id != job_id:
            raw = self._tell_status(effective_job_id)

        destination_root = destination.resolve()
        raw_files = raw.get("files") or []
        metadata_placeholder = bool(raw_files) and all(
            Path(str(item.get("path") or "")).name.startswith("[METADATA]") for item in raw_files
        )
        files: list[TransportFile] = []
        for index, item in enumerate(() if metadata_placeholder else raw_files, start=1):
            raw_path = Path(str(item.get("path") or ""))
            try:
                resolved = raw_path.resolve()
                relative = resolved.relative_to(destination_root).as_posix()
            except (OSError, ValueError) as exc:
                raise TransportError("unsafe_transport_path", "aria2 reported a path outside the job staging directory") from exc
            selected = str(item.get("selected", "true")).casefold() == "true"
            files.append(
                TransportFile(
                    index=index,
                    path=relative,
                    length=int(item.get("length") or 0),
                    completed_length=int(item.get("completedLength") or 0),
                    selected=selected,
                )
            )

        raw_state = str(raw.get("status") or "unknown")
        state = {
            "active": "downloading",
            "waiting": "waiting",
            "paused": "paused",
            "complete": "complete",
            "error": "error",
            "removed": "cancelled",
        }.get(raw_state, "unknown")
        metadata_ready = bool(files) and not metadata_placeholder
        return TransportStatus(
            job_id=effective_job_id,
            state=state,
            total_length=int(raw.get("totalLength") or 0),
            completed_length=int(raw.get("completedLength") or 0),
            files=tuple(files),
            metadata_ready=metadata_ready,
            error_code=(str(raw.get("errorCode")) if raw.get("errorCode") else None),
            error_message=(str(raw.get("errorMessage"))[:500] if raw.get("errorMessage") else None),
        )

    def select_files(self, job_id: str, file_indices: tuple[int, ...]) -> None:
        if not file_indices or any(index < 1 for index in file_indices):
            raise TransportError("invalid_file_selection", "Select at least one valid torrent file")
        selection = ",".join(str(index) for index in sorted(set(file_indices)))
        self._call("aria2.changeOption", [job_id, {"select-file": selection}])
        try:
            self._call("aria2.unpause", [job_id])
        except TransportError as exc:
            # A job can become active between changeOption and unpause.
            if exc.code != "aria2_rpc_error":
                raise

    def cancel(self, job_id: str) -> None:
        try:
            self._call("aria2.forceRemove", [job_id])
        except TransportError:
            # Completed/error results are no longer removable from the active set.
            pass
        try:
            self._call("aria2.removeDownloadResult", [job_id])
        except TransportError:
            pass

    def _tell_status(self, job_id: str) -> dict[str, Any]:
        try:
            result = self._call("aria2.tellStatus", [job_id, self._STATUS_KEYS])
        except TransportError as active_error:
            try:
                result = self._call("aria2.tellStopped", [0, 1000, self._STATUS_KEYS])
                result = next((item for item in result if item.get("gid") == job_id), None)
            except TransportError:
                result = None
            if result is None:
                raise active_error
        if not isinstance(result, dict):
            raise TransportError("transport_status_invalid", "aria2 returned an invalid status payload")
        return result

    def _call(self, method: str, params: list[Any]) -> Any:
        with self._counter_lock:
            self._counter += 1
            request_id = f"cwa-{self._counter}-{uuid.uuid4().hex[:8]}"
        authenticated_params = [f"token:{self.rpc_secret}", *params]
        payload = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": authenticated_params}
        try:
            response = self.session.post(
                self.rpc_url,
                json=payload,
                timeout=(3.0, self.timeout_seconds),
                allow_redirects=False,
            )
            response.raise_for_status()
            body = response.json()
        except (requests.RequestException, ValueError) as exc:
            raise TransportError("transport_unavailable", "aria2 RPC is unavailable") from exc
        if body.get("error"):
            error = body["error"]
            message = str(error.get("message") or "aria2 request failed")[:500]
            raise TransportError("aria2_rpc_error", message)
        return body.get("result")
