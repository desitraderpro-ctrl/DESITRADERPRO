"""Private Windows browser storage, independent of all EA account/analytics stores."""

import csv
import io
import os
import shutil
import subprocess
import zipfile
from pathlib import Path

from .security import dpapi
from .vendor_policy import WEBSITES

MAX_STORAGE_BYTES = 512 * 1024 * 1024


def extended_windows_path(path: Path) -> Path:
    """Archive filesystem operations may exceed MAX_PATH in a long data root."""
    if os.name != "nt":
        return path
    value = str(path.absolute())
    if value.startswith("\\\\?\\"):
        return path
    if value.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + value[2:])
    return Path("\\\\?\\" + value)


def private_directory(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        raise RuntimeError("Persistent vendor sessions require Windows protection")
    result = subprocess.run(
        ["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True,
        check=True, creationflags=subprocess.CREATE_NO_WINDOW, timeout=10,
    )
    sid = next(csv.reader(io.StringIO(result.stdout)))[1]
    if not sid.startswith("S-1-") or not all(c in "S0123456789-" for c in sid):
        raise RuntimeError("Unable to identify the Windows session owner")
    subprocess.run(
        ["icacls", str(path), "/inheritance:r", "/grant:r", f"*{sid}:(OI)(CI)F",
         "*S-1-5-18:(OI)(CI)F"],
        capture_output=True, check=True, creationflags=subprocess.CREATE_NO_WINDOW, timeout=10,
    )


class SecureSessionManager:
    """DPAPI seals cleanly closed profiles; active/crash storage is protected by ACL.

    Does not extract cookies or extend their expiry. Does not save password inputs.
    A process lock is held by the owning PersistentBrowserProfile until sealing.
    """

    def __init__(self, root: Path, key: str):
        if key not in WEBSITES:
            raise ValueError("Unknown vendor")
        self.directory = root / key
        private_directory(self.directory)
        self.live = self.directory / "active"
        self.sealed = self.directory / "session.dpapi"

    def restore(self) -> Path:
        # A failed/crashed prior shutdown may leave newer Chromium recovery files.
        if self.live.exists():
            return self.live
        if not self.sealed.exists():
            self.live.mkdir()
            return self.live
        if self.sealed.stat().st_size > MAX_STORAGE_BYTES:
            raise RuntimeError("Protected browser state exceeds the storage limit")
        data = dpapi(self.sealed.read_bytes(), decrypt=True)
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            members = archive.infolist()
            if sum(member.file_size for member in members) > MAX_STORAGE_BYTES:
                raise RuntimeError("Browser state exceeds the storage limit")
            for member in members:
                target = (self.live / member.filename).resolve()
                if not target.is_relative_to(self.live.resolve()) or "\\" in member.filename:
                    raise RuntimeError("Invalid protected browser state")
            staging = self.directory / "restoring"
            archive_staging = extended_windows_path(staging)
            if staging.exists():
                shutil.rmtree(archive_staging)
            staging.mkdir()
            try:
                archive.extractall(archive_staging)
                staging.replace(self.live)
            except Exception:
                shutil.rmtree(archive_staging)
                raise
        return self.live

    def seal(self) -> None:
        if not self.live.exists():
            return
        paths = [p for p in self.live.rglob("*") if p.is_file()]
        if sum(p.stat().st_size for p in paths) > MAX_STORAGE_BYTES:
            raise RuntimeError("Browser state exceeds the storage limit")
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in paths:
                if path.is_symlink() or not path.resolve().is_relative_to(self.live.resolve()):
                    raise RuntimeError("Unexpected browser storage link")
                archive.write(path, path.relative_to(self.live).as_posix())
        protected = dpapi(buffer.getvalue())
        temporary = self.directory / "session.dpapi.tmp"
        temporary.write_bytes(protected)
        temporary.replace(self.sealed)
        # Delete only this closed profile, after the protected archive is committed.
        if self.live.resolve() != (self.directory.resolve() / "active"):
            raise RuntimeError("Invalid browser state directory")
        shutil.rmtree(self.live)
