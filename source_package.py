#!/usr/bin/env python3
"""Safely extract a ZIP containing one supported 3D model and its companion assets."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import stat
import tempfile
import zipfile
import zlib


_PACKAGE_MARKER = ".weaponmod_source_package.json"
MODEL_SUFFIXES = frozenset({
    ".fbx",
    ".pmx",
    ".blend",
    ".glb",
    ".gltf",
    ".obj",
    ".dae",
    ".stl",
    ".ply",
})
_MAX_ENTRIES = 10_000
_MAX_UNCOMPRESSED_SIZE = 2 * 1024 * 1024 * 1024
_COPY_CHUNK_SIZE = 1024 * 1024


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while True:
            chunk = source.read(_COPY_CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _safe_member_path(info: zipfile.ZipInfo) -> tuple[Path, bool]:
    raw_name = info.filename
    normalized = raw_name.replace("\\", "/")
    is_directory = info.is_dir()
    if is_directory and normalized.endswith("/"):
        normalized = normalized[:-1]
    windows_path = PureWindowsPath(normalized)
    parts = normalized.split("/")
    if (
        "\x00" in raw_name
        or normalized.startswith("/")
        or PurePosixPath(normalized).is_absolute()
        or windows_path.is_absolute()
        or windows_path.drive
        or any(part in ("", "..") for part in parts)
    ):
        raise ValueError(f"Path ZIP tidak aman: {raw_name}")
    safe_parts = [part for part in parts if part != "."]
    if not safe_parts:
        if is_directory:
            return Path("."), True
        raise ValueError(f"Path ZIP tidak valid: {raw_name}")
    if any(
        any(character in '<>:"|?*' for character in part)
        or part.endswith((".", " "))
        for part in safe_parts
    ):
        raise ValueError(f"Nama file ZIP tidak valid di Windows: {raw_name}")

    mode = info.external_attr >> 16
    entry_type = stat.S_IFMT(mode)
    allowed_types = (0, stat.S_IFDIR) if is_directory else (0, stat.S_IFREG)
    if entry_type == stat.S_IFLNK or entry_type not in allowed_types:
        raise ValueError(f"Tipe entry ZIP tidak didukung: {raw_name}")
    if info.flag_bits & 0x1:
        raise ValueError(f"Entry ZIP terenkripsi tidak didukung: {raw_name}")

    relative = Path(*safe_parts)
    if relative.as_posix().casefold() == _PACKAGE_MARKER.casefold():
        raise ValueError(f"Nama entry ZIP dicadangkan: {raw_name}")
    return relative, is_directory


def _manifest_relative_path(value: str) -> Path:
    normalized = value.replace("\\", "/")
    windows_path = PureWindowsPath(normalized)
    parts = normalized.split("/")
    if (
        not normalized
        or normalized.startswith("/")
        or PurePosixPath(normalized).is_absolute()
        or windows_path.is_absolute()
        or windows_path.drive
        or any(part in ("", ".", "..") for part in parts)
    ):
        raise ValueError(f"Path pada manifest paket tidak aman: {value}")
    return Path(*parts)


def _package_files(
    zip_file: zipfile.ZipFile,
) -> tuple[list[tuple[zipfile.ZipInfo, Path, bool]], Path]:
    infos = zip_file.infolist()
    if not infos:
        raise ValueError("ZIP tidak berisi file.")
    if len(infos) > _MAX_ENTRIES:
        raise ValueError(f"ZIP berisi terlalu banyak entry (maksimum {_MAX_ENTRIES}).")

    entries = []
    seen_paths: set[str] = set()
    file_paths: set[str] = set()
    model_paths = []
    total_size = 0
    for info in infos:
        relative, is_directory = _safe_member_path(info)
        key = relative.as_posix().casefold()
        if key in seen_paths:
            raise ValueError(f"Path ZIP duplikat atau berbeda kapitalisasi: {info.filename}")
        seen_paths.add(key)
        if not is_directory:
            file_paths.add(key)
            total_size += info.file_size
            if info.file_size < 0 or total_size > _MAX_UNCOMPRESSED_SIZE:
                raise ValueError(
                    "Ukuran total hasil ekstraksi ZIP melebihi batas 2 GiB."
                )
            if relative.suffix.lower() in MODEL_SUFFIXES:
                model_paths.append(relative)
        entries.append((info, relative, is_directory))

    for file_path in file_paths:
        parent = PurePosixPath(file_path).parent
        while str(parent) != ".":
            if parent.as_posix().casefold() in file_paths:
                raise ValueError(f"Path file ZIP bertabrakan dengan folder: {file_path}")
            parent = parent.parent

    if len(model_paths) != 1:
        names = ", ".join(path.as_posix() for path in model_paths) or "tidak ada"
        raise ValueError(
            "ZIP harus berisi tepat satu model yang didukung Blender; ditemukan "
            f"{len(model_paths)} ({names})."
        )
    return entries, model_paths[0]


def _existing_package_model(destination: Path, archive_hash: str) -> Path | None:
    marker = destination / _PACKAGE_MARKER
    if not destination.exists():
        return None
    if not marker.is_file():
        raise ValueError(
            f"Folder paket sudah ada tanpa manifest yang cocok: {destination}"
        )
    try:
        metadata = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"Manifest paket sumber tidak valid: {marker}") from error
    if not isinstance(metadata, dict) or metadata.get("archive_sha256") != archive_hash:
        raise ValueError(f"Folder paket tidak cocok dengan ZIP yang dipilih: {destination}")
    model_relative = metadata.get("model")
    files = metadata.get("files")
    if not isinstance(model_relative, str) or not isinstance(files, list):
        raise ValueError(f"Manifest paket sumber tidak lengkap: {marker}")
    model_path = _manifest_relative_path(model_relative)
    if model_path.suffix.lower() not in MODEL_SUFFIXES:
        raise ValueError(f"Manifest paket tidak menunjuk model yang didukung: {marker}")
    for relative_text in files:
        if not isinstance(relative_text, str):
            raise ValueError(f"Daftar file paket sumber tidak valid: {marker}")
        target = destination / _manifest_relative_path(relative_text)
        if not target.is_file():
            raise ValueError(f"File paket sumber hilang setelah ekstraksi: {target}")
    model = destination / model_path
    if not model.is_file():
        raise ValueError(f"Model sumber tidak ditemukan pada paket: {model}")
    return model


def extract_model_package(zip_path: Path, destination_root: Path) -> Path:
    """Extract one model and all companion files, preserving ZIP-relative paths."""
    if not zip_path.is_file():
        raise FileNotFoundError(f"File ZIP tidak ditemukan: {zip_path}")
    archive_hash = _sha256_file(zip_path)
    safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", zip_path.stem).strip("._-")
    safe_stem = (safe_stem or "model")[:64]
    destination_root.mkdir(parents=True, exist_ok=True)
    destination = destination_root / f"{safe_stem}_{archive_hash[:12]}"
    existing_model = _existing_package_model(destination, archive_hash)
    if existing_model is not None:
        return existing_model

    try:
        archive = zipfile.ZipFile(zip_path)
    except (OSError, zipfile.BadZipFile) as error:
        raise ValueError(f"ZIP model tidak dapat dibuka: {zip_path}") from error

    with archive:
        try:
            entries, model_relative = _package_files(archive)
        except (EOFError, UnicodeError, zipfile.BadZipFile) as error:
            raise ValueError(f"Struktur ZIP model tidak valid: {zip_path}") from error
        file_names = [
            relative.as_posix()
            for _, relative, is_directory in entries
            if not is_directory
        ]
        metadata = {
            "archive_sha256": archive_hash,
            "model": model_relative.as_posix(),
            "files": file_names,
        }
        try:
            with tempfile.TemporaryDirectory(
                prefix=f".{destination.name}.",
                dir=destination_root,
            ) as staging_name:
                staging = Path(staging_name)
                total_written = 0
                for info, relative, is_directory in entries:
                    target = staging / relative
                    if is_directory:
                        target.mkdir(parents=True, exist_ok=True)
                        continue
                    target.parent.mkdir(parents=True, exist_ok=True)
                    written = 0
                    with archive.open(info, "r") as source, target.open("xb") as output:
                        while True:
                            chunk = source.read(_COPY_CHUNK_SIZE)
                            if not chunk:
                                break
                            written += len(chunk)
                            total_written += len(chunk)
                            if (
                                written > info.file_size
                                or total_written > _MAX_UNCOMPRESSED_SIZE
                            ):
                                raise ValueError("Ukuran hasil ekstraksi ZIP melampaui batas.")
                            output.write(chunk)
                    if written != info.file_size:
                        raise ValueError(f"Ukuran entry ZIP tidak cocok: {info.filename}")

                marker = staging / _PACKAGE_MARKER
                with marker.open("x", encoding="utf-8") as output:
                    json.dump(metadata, output, indent=2)
                    output.write("\n")
                if _sha256_file(zip_path) != archive_hash:
                    raise ValueError("Isi ZIP berubah selama proses ekstraksi.")
                os.rename(staging, destination)
        except (
            EOFError,
            NotImplementedError,
            OSError,
            RuntimeError,
            zipfile.BadZipFile,
            zlib.error,
        ) as error:
            raise ValueError(f"Gagal mengekstrak paket model {zip_path}: {error}") from error

    model = destination / model_relative
    if not model.is_file():
        raise ValueError(f"Model sumber tidak ditemukan setelah ekstraksi: {model}")
    return model
