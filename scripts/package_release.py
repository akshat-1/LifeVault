#!/usr/bin/env python3
"""Build the release archives from a checkout whose web UI is already built.

    cd frontend && npm ci && npm run build && cd ..
    python scripts/package_release.py            # -> release/

Produces, for version X (from backend/pyproject.toml):
    lifevault-X.tar.gz          Linux and macOS (LF line endings, executable launcher)
    lifevault-X-windows.zip     Windows (lifevault.cmd with CRLF)
    SHA256SUMS.txt

Each archive holds the Python backend, the prebuilt web UI, the launchers, README and
LICENSE. Users need Python 3.11+ only: no Node.js, no build step.
"""

from __future__ import annotations

import hashlib
import io
import re
import sys
import tarfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "release"

INCLUDE = [
    "backend/app",
    "backend/pyproject.toml",
    "frontend/dist",
    "lifevault",
    "lifevault.cmd",
    "README.md",
    "LICENSE",
]
SKIP_PARTS = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
SKIP_SUFFIXES = {".pyc", ".pyo"}
EXECUTABLE = {"lifevault"}


def version() -> str:
    text = (ROOT / "backend" / "pyproject.toml").read_text()
    match = re.search(r'^version\s*=\s*"([^"]+)"', text, re.M)
    if not match:
        sys.exit("version not found in backend/pyproject.toml")
    return match.group(1)


def files() -> list[Path]:
    out: list[Path] = []
    for entry in INCLUDE:
        path = ROOT / entry
        if not path.exists():
            sys.exit(f"missing {entry}" + (" (run `npm run build` in frontend/)" if "dist" in entry else ""))
        candidates = [path] if path.is_file() else sorted(p for p in path.rglob("*") if p.is_file())
        for p in candidates:
            rel = p.relative_to(ROOT)
            if SKIP_PARTS & set(rel.parts) or p.suffix in SKIP_SUFFIXES:
                continue
            out.append(p)
    return out


def content(path: Path, windows: bool) -> bytes:
    data = path.read_bytes()
    if path.name.endswith((".cmd", ".bat")):
        return data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    if path.name == "lifevault":
        return data.replace(b"\r\n", b"\n")
    return data


def build_tar(target: Path, prefix: str, paths: list[Path], mtime: float) -> None:
    with tarfile.open(target, "w:gz", format=tarfile.PAX_FORMAT) as tar:
        for p in paths:
            rel = p.relative_to(ROOT).as_posix()
            if rel == "lifevault.cmd":
                continue  # the Windows launcher belongs in the zip
            data = content(p, windows=False)
            info = tarfile.TarInfo(f"{prefix}/{rel}")
            info.size, info.mtime = len(data), mtime
            info.mode = 0o755 if p.name in EXECUTABLE else 0o644
            info.uname = info.gname = "lifevault"
            tar.addfile(info, io.BytesIO(data))


def build_zip(target: Path, prefix: str, paths: list[Path], mtime: float) -> None:
    stamp = time.gmtime(mtime)[:6]
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for p in paths:
            rel = p.relative_to(ROOT).as_posix()
            if rel == "lifevault":
                continue  # the POSIX launcher belongs in the tarball
            info = zipfile.ZipInfo(f"{prefix}/{rel}", date_time=stamp)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, content(p, windows=True))


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    ver = version()
    paths = files()
    if not (ROOT / "frontend/dist/index.html").exists():
        sys.exit("frontend/dist/index.html missing: build the web UI first")
    OUT.mkdir(exist_ok=True)
    mtime = float(int(time.time()))
    prefix = f"lifevault-{ver}"
    tar_path = OUT / f"{prefix}.tar.gz"
    zip_path = OUT / f"{prefix}-windows.zip"
    build_tar(tar_path, prefix, paths, mtime)
    build_zip(zip_path, prefix, paths, mtime)
    sums = OUT / "SHA256SUMS.txt"
    sums.write_text("".join(f"{sha256(p)}  {p.name}\n" for p in (tar_path, zip_path)))
    for p in (tar_path, zip_path, sums):
        print(f"{p.relative_to(ROOT)}  {p.stat().st_size / 1024:,.0f} KiB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
