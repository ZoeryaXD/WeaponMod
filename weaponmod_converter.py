#!/usr/bin/env python3
"""MHGU weapon ARC/TEX/MRL tools and fixed-topology MOD position patcher."""

from __future__ import annotations

import argparse
from collections.abc import Callable
import copy
import hashlib
import io
import json
import math
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import struct
import sys
import tempfile
import zlib

import numpy as np
from PIL import Image


ARC_MAGIC = b"ARC\0"
TEX_MAGIC = b"TEX\0"
MOD_MAGIC = b"MOD\0"
MRL_MAGIC = b"MRL\0"
GU_ARC_VERSION = 0x11
TEX_VERSION_GU = 0xA0
MRL_VERSION = 0x22
MRL_TEXTURE_TABLE_OFFSET = 0x28
MRL_TEXTURE_RECORD_SIZE = 0x4C
MRL_TEXTURE_NAME_SIZE = 0x40
# Keep generated weapon albedo selectors within the range used by native game assets.
MRL_MAX_WEAPON_ALBEDO_SLOT = 3
CHARGE_AURA_SOURCE_MATERIAL = "__WeaponModChargeAura__"
CHARGE_AURA_SURFACE_OFFSET = 0.5
CHARGE_AURA_SURFACE_OFFSET_MIN = 0.25
CHARGE_AURA_SURFACE_OFFSET_MAX = 3.0
CHARGE_AURA_SURFACE_OFFSET_STEP = 0.25
MRL_GU_SHADER_PACKAGE_HASH = 0xB2D34C60
MRL_TRANSPARENCY_RECORD = 0x171DD572
MRL_TRANSPARENCY_ALPHA = 0x8E54A573
MRL_BLEND_STATE = 0xD3B1D18E
MRL_BLEND_DEPTH_STATE = 0x7D2F61BB
MRL_BLEND_FLAGS = 0x91800000
MRL_WEAPON_PARAMETER_SIZE = 800
MRL_WEAPON_DESCRIPTOR_COUNT = 29
MRL_WEAPON_ALBEDO_DESCRIPTOR_TYPE = 0x371DCDC3
MRL_WEAPON_ALBEDO_DESCRIPTOR_RECORD = 0xCD06F371
# Slot tekstur ketiga pada material weapon (di ken025: swo025_BM+A, BC4 satu channel).
# Isinya adalah indeks tekstur 1-based; 0 berarti material tidak memakai slot ini.
MRL_WEAPON_MASK_DESCRIPTOR_TYPE = 0x385DCDC3
MRL_WEAPON_MASK_DESCRIPTOR_RECORD = 0x0ED1B385
MRL_MASK_IMAGE_SUFFIXES = (".png", ".tga", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp")
MASK_FLAT_TEXTURE_SIZE = 64
TEXTURE_ATLAS_MAX_DIMENSION = 2480
TEXTURE_ATLAS_PADDING = 4
MOD_MAX_MESH_VERTICES = 0xFFFF
MRL_SPECULAR_COLOR_OFFSETS = (368, 372, 376)
MRL_REFLECTION_COLOR_OFFSETS = (656, 660, 664)
TYPE_EXTENSIONS = {
    0x241F5DEB: ".tex",
    0x2749C8A8: ".mrl",
    0x58A15856: ".mod",
}
EXTENSION_TYPES = {value: key for key, value in TYPE_EXTENSIONS.items()}
GU_TEXTURE_FORMATS = {
    0x13: ("bc1", 8),
    0x14: ("bc1", 8),
    0x17: ("bc3", 16),
    0x19: ("bc4", 8),
    0x1F: ("bc5", 16),
    0x07: ("rgba8", 4),
}
GU_TEXTURE_FORMAT_IDS = {
    "bc1": 0x13,
    "bc3": 0x17,
    "bc4": 0x19,
    "bc5": 0x1F,
    "rgba8": 0x07,
}
MOD_VERTEX_FORMATS = {
    0xB0983013: 12,
    0xD877801B: 32,
    0xA8FAB018: 20,
    0x0CB68015: 20,
    0x14D40022: 28,
    0xCBF6C01A: 24,
    0xC31F201D: 24,
    0xA013501F: 28,
    0x64593025: 40,
    0x707FB01C: 36,
    0x1B9A2021: 40,
    0xDB7DA014: 16,
    0xB3921020: 36,
}
MOD_PREVIEW_UV_OFFSETS = {
    0xD877801B: 16,
    0xA8FAB018: 16,
    0x14D40022: 20,
    0xCBF6C01A: 16,
    0xC31F201D: 16,
    0xA013501F: 16,
    0x64593025: 20,
    0x707FB01C: 16,
    0x1B9A2021: 20,
    0xB3921020: 20,
}
MANIFEST_NAME = "_weaponmod_manifest.json"


def _safe_relative_path(name: str) -> Path:
    normalized = name.replace("\\", "/")
    rel = PurePosixPath(normalized)
    win_rel = PureWindowsPath(normalized.replace("/", "\\"))
    if (
        rel.is_absolute()
        or win_rel.is_absolute()
        or win_rel.drive
        or not rel.parts
        or any(part in ("", ".", "..") for part in rel.parts)
    ):
        raise ValueError(f"Path entry ARC tidak aman: {name!r}")
    return Path(*rel.parts)


def _atomic_write(path: Path, payload: bytes, force: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and not force:
        raise FileExistsError(f"File sudah ada (gunakan --force untuk menimpa): {path}")
    temp_name = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
            temp_name = temp.name
            temp.write(payload)
        os.replace(temp_name, path)
    finally:
        if temp_name and os.path.exists(temp_name):
            os.unlink(temp_name)


def read_arc(path: Path) -> tuple[int, list[dict[str, object]]]:
    data = path.read_bytes()
    if len(data) < 12 or data[:4] != ARC_MAGIC:
        raise ValueError(f"Bukan ARC yang dikenali: {path}")
    version, count = struct.unpack_from("<HH", data, 4)
    if 12 + count * 80 > len(data):
        raise ValueError("Tabel entry ARC terpotong.")

    entries = []
    for index in range(count):
        offset = 12 + index * 80
        raw_name = data[offset:offset + 64].split(b"\0", 1)[0]
        name = raw_name.decode("ascii")
        type_hash, compressed_size, packed_size, data_offset = struct.unpack_from(
            "<IIII", data, offset + 64
        )
        data_size = packed_size & 0x1FFFFFFF
        if data_offset + compressed_size > len(data):
            raise ValueError(f"Data entry ARC terpotong: {name}")
        payload = zlib.decompress(data[data_offset:data_offset + compressed_size])
        if len(payload) != data_size:
            raise ValueError(f"Ukuran hasil dekompresi tidak cocok: {name}")
        entries.append({
            "path": name,
            "type_hash": type_hash,
            "flags": packed_size >> 29,
            "data": payload,
        })
    return version, entries


def unpack_arc(source: Path, destination: Path, force: bool = False) -> int:
    version, entries = read_arc(source)
    destination.mkdir(parents=True, exist_ok=True)
    manifest_path = destination / MANIFEST_NAME
    outputs = []
    manifest_entries = []
    for entry in entries:
        rel = _safe_relative_path(str(entry["path"]))
        type_hash = int(entry["type_hash"])
        suffix = TYPE_EXTENSIONS.get(type_hash, f".{type_hash:08x}")
        output = destination / rel.parent / (rel.name + suffix)
        outputs.append((output, bytes(entry["data"])))
        manifest_entries.append({
            "path": entry["path"],
            "type_hash": type_hash,
            "flags": int(entry["flags"]),
            "file": output.relative_to(destination).as_posix(),
        })

    existing = [path for path, _ in outputs if path.exists()]
    if existing and not force:
        raise FileExistsError(
            f"{len(existing)} output sudah ada di {destination}; gunakan --force atau folder kosong."
        )
    for output, payload in outputs:
        _atomic_write(output, payload, force=True)
    manifest = {
        "format": "MHGU ARC",
        "version": version,
        "entries": manifest_entries,
    }
    manifest_bytes = (json.dumps(manifest, indent=2) + "\n").encode("utf-8")
    _atomic_write(manifest_path, manifest_bytes, force=force)
    return len(entries)


def _build_gu_arc(entries: list[tuple[str, int, int, bytes]], level: int = 9) -> bytes:
    count = len(entries)
    header_size = 12 + count * 80
    data_start = (header_size + 0x7FFF) & ~0x7FFF
    table = bytearray()
    blobs = []
    cursor = data_start
    for name, type_hash, flags, payload in entries:
        name_bytes = name.encode("ascii")
        if len(name_bytes) >= 64:
            raise ValueError(f"Path ARC lebih panjang dari 63 byte: {name}")
        if flags != 2:
            raise ValueError(f"Flag ARC {flags} tidak didukung untuk output GU v0x11.")
        compressed = zlib.compress(payload, level)
        table.extend(name_bytes.ljust(64, b"\0"))
        table.extend(struct.pack(
            "<IIII", type_hash, len(compressed), len(payload) | (flags << 29), cursor
        ))
        blobs.append(compressed)
        cursor += len(compressed)
    output = bytearray(struct.pack("<4sHHI", ARC_MAGIC, GU_ARC_VERSION, count, 0))
    output.extend(table)
    output.extend(bytes(data_start - len(output)))
    for blob in blobs:
        output.extend(blob)
    return bytes(output)


def arc_entry_name(path: str) -> str:
    """Nama entri ARC game: pemisah backslash, persis seperti entri asli dan path di MRL."""
    return _safe_relative_path(path).as_posix().replace("/", "\\")


def audit_arc_texture_names(entries: list[tuple[str, int, int, bytes]]) -> list[str]:
    """Cari referensi TEX di MRL yang hanya cocok dengan entri ARC secara longgar.

    Game mencari TEX dengan string path persis seperti di MRL. Entri yang hanya beda
    pemisah path atau huruf besar/kecil tidak akan ditemukan, dan material jatuh ke
    tekstur putih bawaan, padahal editor yang toleran tetap menampilkannya dengan benar.
    """
    tex_type = EXTENSION_TYPES[".tex"]
    mrl_type = EXTENSION_TYPES[".mrl"]

    def loose(name: str) -> str:
        return name.replace("/", "\\").casefold()

    exact = {name for name, type_hash, _, _ in entries if type_hash == tex_type}
    by_loose = {loose(name): name for name in exact}
    problems = []
    for name, type_hash, _, payload in entries:
        if type_hash != mrl_type:
            continue
        try:
            texture_paths = parse_mrl(payload)["texture_paths"]
        except ValueError:
            continue  # MRL versi lain: bukan tanggung jawab audit ini
        for texture_path in texture_paths:
            if texture_path in exact:
                continue
            near = by_loose.get(loose(str(texture_path)))
            if near is not None:
                problems.append(
                    f"MRL {name!r} merujuk TEX {texture_path!r}, tetapi entri ARC bernama "
                    f"{near!r}; game tidak akan menemukan TEX itu."
                )
    return problems


def _texture_atlas_image_key(image_path: str | None) -> str:
    if not image_path:
        return "__weaponmod_flat_albedo__"
    return str(Path(image_path).resolve()).casefold()


def _add_arc_replacement(
    payloads: dict[tuple[str, int], bytes],
    sources: dict[tuple[str, int], Path],
    archive_path: str,
    source_path: Path,
) -> None:
    extension = source_path.suffix.lower()
    type_hash = EXTENSION_TYPES.get(extension)
    if type_hash is None:
        raise ValueError(f"Tipe file pengganti belum didukung: {source_path}")
    if not source_path.is_file():
        raise FileNotFoundError(f"File pengganti tidak ditemukan: {source_path}")
    key = (_safe_relative_path(archive_path).as_posix(), type_hash)
    data = source_path.read_bytes()
    if extension == ".tex":
        parse_tex(data)
    elif extension == ".mrl":
        parse_mrl(data)
    elif extension == ".mod":
        parse_mod(data)
    existing = payloads.get(key)
    if existing is not None:
        if existing != data:
            raise ValueError(
                f"Beberapa MOD menghasilkan aset berbeda untuk entry bersama "
                f"{archive_path}; atlas bersama tidak dapat dibuat."
            )
        return
    payloads[key] = data
    sources[key] = source_path.resolve()


def _archive_texture_file(source_dir: Path, archive_path: str) -> Path:
    relative = _safe_relative_path(archive_path.replace("\\", "/")).with_suffix(".tex")
    return source_dir / relative


def _base_albedo_slot(
    mrl_data: bytes,
    assets: dict[str, object],
) -> tuple[int, str]:
    info = parse_mrl(mrl_data)
    texture_paths = [str(path) for path in info["texture_paths"]]
    normalized_slots = {
        _safe_relative_path(path.replace("\\", "/")).as_posix().casefold(): index + 1
        for index, path in enumerate(texture_paths)
    }
    candidates = []
    replaced_textures = assets.get("replaced_textures", [])
    if isinstance(replaced_textures, list):
        candidates.extend(
            str(item["archive_path"])
            for item in replaced_textures
            if isinstance(item, dict)
            and isinstance(item.get("archive_path"), str)
            and PurePosixPath(
                str(item["archive_path"]).replace("\\", "/")
            ).name.casefold().endswith("_bm")
        )
    candidates.extend(
        path for path in texture_paths
        if PurePosixPath(path.replace("\\", "/")).name.casefold().endswith("_bm")
    )
    for candidate in candidates:
        normalized = _safe_relative_path(candidate.replace("\\", "/")).as_posix().casefold()
        slot = normalized_slots.get(normalized)
        if slot is not None:
            return slot, _safe_relative_path(candidate.replace("\\", "/")).as_posix()
    raise ValueError(
        f"MRL {assets.get('archive_mrl_path')!r} tidak memiliki slot tekstur base *_BM "
        "untuk atlas bersama."
    )


def _prepare_shared_texture_atlases(
    source_dir: Path,
    atlas_builds: list[tuple[str, Path, Path]],
    replacement_payloads: dict[tuple[str, int], bytes],
    replacement_sources: dict[tuple[str, int], Path],
) -> list[str]:
    grouped: dict[str, list[dict[str, object]]] = {}
    for mod_archive_path, mod_path, assets_path in atlas_builds:
        assets = json.loads(assets_path.read_text(encoding="utf-8"))
        if (
            not isinstance(assets, dict)
            or assets.get("schema_version") != 1
            or assets.get("archive_mrl_path") != mod_archive_path
            or not isinstance(assets.get("material_plan"), list)
            or not isinstance(assets.get("replaced_textures", []), list)
            or not isinstance(assets.get("mrl_output"), str)
        ):
            raise ValueError(f"Manifest atlas bersama tidak valid: {assets_path}")
        mrl_archive_path = _safe_relative_path(
            str(assets["archive_mrl_path"])
        ).as_posix()
        group_key = PurePosixPath(mrl_archive_path).parent.as_posix().casefold()
        grouped.setdefault(group_key, []).append({
            "mod_archive_path": mod_archive_path,
            "mod_path": mod_path,
            "assets_path": assets_path,
            "assets": assets,
        })

    atlas_groups: set[str] = set()
    summaries = []
    for group_key, builds in grouped.items():
        if any(build["assets"].get("texture_binding") != "reuse" for build in builds):
            continue
        material_records: dict[str, Path | None] = {}
        build_materials: list[dict[str, object]] = []
        for build in builds:
            assets = build["assets"]
            material_plan = assets["material_plan"]
            if not material_plan:
                continue
            mod_material_images: dict[int, str] = {}
            mrl_bindings: dict[int, int] = {}
            for item in material_plan:
                if not isinstance(item, dict):
                    raise ValueError(f"Material plan atlas tidak valid: {build['assets_path']}")
                image_value = item.get("albedo_image")
                if image_value is not None and not isinstance(image_value, str):
                    raise ValueError(
                        f"Path albedo atlas tidak valid: {build['assets_path']}"
                    )
                image_path = str(image_value) if image_value else None
                image_key = _texture_atlas_image_key(image_path)
                material_records.setdefault(
                    image_key,
                    Path(image_path) if image_path else None,
                )
                try:
                    mod_material_index = int(item["mod_material_index"])
                    mrl_material_index = int(item["target_index"])
                except (KeyError, TypeError, ValueError) as error:
                    raise ValueError(
                        f"Indeks material atlas tidak valid: {build['assets_path']}"
                    ) from error
                previous_image = mod_material_images.get(mod_material_index)
                if previous_image is not None and previous_image != image_key:
                    raise ValueError(
                        f"Material MOD {mod_material_index} memakai beberapa tekstur "
                        f"berbeda pada {build['assets_path']}."
                    )
                mod_material_images[mod_material_index] = image_key
                mrl_bindings[mrl_material_index] = 0
            build_materials.append({
                **build,
                "mod_material_images": mod_material_images,
                "mrl_bindings": mrl_bindings,
            })

        if len(material_records) < 2:
            continue
        if not build_materials:
            continue
        manual_override = False
        for build in build_materials:
            assets = build["assets"]
            mod_archive = _safe_relative_path(
                str(build["mod_archive_path"])
            ).as_posix()
            mod_key = (mod_archive, EXTENSION_TYPES[".mod"])
            mod_source = replacement_sources.get(mod_key)
            if mod_source is not None and mod_source != Path(build["mod_path"]).resolve():
                manual_override = True
            mrl_archive = _safe_relative_path(
                str(assets["archive_mrl_path"])
            ).as_posix()
            mrl_key = (mrl_archive, EXTENSION_TYPES[".mrl"])
            expected_mrl = Path(str(assets["mrl_output"])).resolve()
            mrl_source = replacement_sources.get(mrl_key)
            if mrl_source is not None and mrl_source != expected_mrl:
                manual_override = True
        if manual_override:
            continue

        atlas_image, transforms, resized = create_texture_atlas(material_records)
        group_name = PurePosixPath(group_key).name or "weapon"
        group_suffix = hashlib.sha256(group_key.encode("utf-8")).hexdigest()[:8]
        generated = source_dir / "generated"
        generated.mkdir(parents=True, exist_ok=True)
        png_output = generated / f"{group_name}_{group_suffix}_shared_atlas.png"
        png_buffer = io.BytesIO()
        Image.fromarray(atlas_image).save(png_buffer, format="PNG")
        _atomic_write(png_output, png_buffer.getvalue(), force=True)

        compression_modes = {
            str(build["assets"].get("texture_compression", "template"))
            for build in build_materials
        }
        compression = (
            next(iter(compression_modes))
            if len(compression_modes) == 1
            else "auto"
        )
        if compression not in ("template", "auto", "bc1", "bc3"):
            raise ValueError(f"Kompresi atlas tidak dikenal: {compression!r}.")
        size_limits = [
            int(build["assets"]["texture_max_size"])
            for build in build_materials
            if build["assets"].get("texture_max_size") is not None
        ]
        max_dimension = min([TEXTURE_ATLAS_MAX_DIMENSION, *size_limits])

        atlas_texture_outputs: dict[str, tuple[str, Path, bytes]] = {}
        shared_mrl_outputs: dict[str, dict[str, object]] = {}
        actual_dimensions = (int(atlas_image.shape[1]), int(atlas_image.shape[0]))
        for build in build_materials:
            assets = build["assets"]
            mrl_path = Path(str(assets["mrl_output"]))
            mrl_data = mrl_path.read_bytes()
            target_slot, target_texture_path = _base_albedo_slot(mrl_data, assets)
            mrl_archive = _safe_relative_path(
                str(assets["archive_mrl_path"])
            ).as_posix()
            mrl_key = mrl_archive
            shared_mrl = shared_mrl_outputs.setdefault(mrl_key, {
                "archive_path": mrl_archive,
                "mrl_path": mrl_path,
                "mrl_data": mrl_data,
                "target_slot": target_slot,
                "target_texture_path": _safe_relative_path(target_texture_path).as_posix(),
                "bindings": {},
                "mrl_candidates": [],
            })
            shared_mrl["mrl_candidates"].append(mrl_data)
            target_slot = int(shared_mrl["target_slot"])
            target_key = str(shared_mrl["target_texture_path"])
            template = _archive_texture_file(source_dir, target_key)
            if not template.is_file():
                raise FileNotFoundError(
                    f"TEX template untuk atlas tidak ditemukan: {template}"
                )
            existing_texture_key = (
                target_key,
                EXTENSION_TYPES[".tex"],
            )
            if existing_texture_key in replacement_payloads:
                existing_source = replacement_sources.get(existing_texture_key)
                generated_sources = {
                    Path(str(item["file"])).resolve()
                    for item in assets.get("replaced_textures", [])
                    if isinstance(item, dict) and isinstance(item.get("file"), str)
                }
                if existing_source not in generated_sources:
                    raise ValueError(
                        f"Atlas bersama perlu mengganti {target_key}, tetapi entry itu "
                        "sudah memiliki override TEX manual."
                    )
            if target_key not in atlas_texture_outputs:
                tex_payload = encode_tex_rgba(
                    atlas_image,
                    template,
                    compression=compression,
                    max_dimension=max_dimension,
                )
                tex_output = generated / f"{PurePosixPath(target_key).name}_shared_atlas.tex"
                _atomic_write(tex_output, tex_payload, force=True)
                atlas_texture_outputs[target_key] = (
                    target_key,
                    tex_output,
                    tex_payload,
                )
                tex_info = parse_tex(tex_payload)
                actual_dimensions = (
                    int(tex_info["width"]),
                    int(tex_info["height"]),
                )
            shared_mrl["bindings"].update({
                material_index: target_slot
                for material_index in build["mrl_bindings"]
            })
            mod_transforms = {
                mod_material_index: transforms[image_key]
                for mod_material_index, image_key in build["mod_material_images"].items()
            }
            mod_payload = remap_mod_uvs_to_atlas(
                Path(build["mod_path"]).read_bytes(),
                mod_transforms,
            )
            mod_output = Path(build["mod_path"]).with_name(
                f"{Path(build['mod_path']).stem}_shared_atlas.mod"
            )
            _atomic_write(mod_output, mod_payload, force=True)
            mod_archive = _safe_relative_path(
                str(build["mod_archive_path"])
            ).as_posix()
            mod_key = (mod_archive, EXTENSION_TYPES[".mod"])
            replacement_payloads[mod_key] = mod_payload
            replacement_sources[mod_key] = mod_output.resolve()

        for shared_mrl in shared_mrl_outputs.values():
            patched_candidates = [
                _set_mrl_albedo_slots(
                    candidate,
                    dict(shared_mrl["bindings"]),
                )
                for candidate in shared_mrl["mrl_candidates"]
            ]
            if any(candidate != patched_candidates[0] for candidate in patched_candidates[1:]):
                raise ValueError(
                    f"Beberapa build mengubah MRL bersama "
                    f"{shared_mrl['archive_path']} dengan cara yang tidak dapat "
                    "digabungkan secara aman."
                )
            patched_mrl = patched_candidates[0]
            mrl_path = Path(str(shared_mrl["mrl_path"]))
            patched_mrl_output = mrl_path.with_name(
                f"{mrl_path.stem}_shared_atlas.mrl"
            )
            _atomic_write(patched_mrl_output, patched_mrl, force=True)
            mrl_archive = str(shared_mrl["archive_path"])
            mrl_key = (mrl_archive, EXTENSION_TYPES[".mrl"])
            replacement_payloads[mrl_key] = patched_mrl
            replacement_sources[mrl_key] = patched_mrl_output.resolve()

        for archive_path, tex_output, tex_payload in atlas_texture_outputs.values():
            replacement_key = (archive_path, EXTENSION_TYPES[".tex"])
            replacement_payloads[replacement_key] = tex_payload
            replacement_sources[replacement_key] = tex_output.resolve()

        for build in builds:
            for item in build["assets"].get("replaced_textures", []):
                if isinstance(item, dict) and isinstance(item.get("file"), str):
                    original_path = Path(item["file"]).resolve()
                    for key, source in list(replacement_sources.items()):
                        if key[1] == EXTENSION_TYPES[".tex"] and source == original_path:
                            replacement_sources.pop(key, None)
                            replacement_payloads.pop(key, None)
        atlas_groups.add(group_key)
        width, height = actual_dimensions
        resize_note = (
            " (di-resize)" if resized or max(width, height) < max(atlas_image.shape[:2]) else ""
        )
        summaries.append(
            f"Atlas {group_name}: {len(material_records)} tekstur, "
            f"{width}x{height}px{resize_note}"
        )

    for group_key, builds in grouped.items():
        if group_key in atlas_groups:
            continue
        for build in builds:
            assets = build["assets"]
            mrl_archive = _safe_relative_path(
                str(assets["archive_mrl_path"])
            ).as_posix()
            mrl_key = (mrl_archive, EXTENSION_TYPES[".mrl"])
            mrl_source = Path(str(assets["mrl_output"]))
            existing_mrl_source = replacement_sources.get(mrl_key)
            if existing_mrl_source is None or existing_mrl_source == mrl_source.resolve():
                _add_arc_replacement(
                    replacement_payloads,
                    replacement_sources,
                    mrl_archive,
                    mrl_source,
                )
            for item in assets.get("replaced_textures", []):
                if (
                    not isinstance(item, dict)
                    or not isinstance(item.get("archive_path"), str)
                    or not isinstance(item.get("file"), str)
                ):
                    raise ValueError("Entry TEX pengganti hasil build tidak valid.")
                _add_arc_replacement(
                    replacement_payloads,
                    replacement_sources,
                    item["archive_path"],
                    Path(item["file"]),
                )
    return summaries


def pack_arc(
    source_dir: Path,
    destination: Path,
    force: bool = False,
    replace_entry: str | None = None,
    replacement_mod: Path | None = None,
    replace_files: list[tuple[str, Path]] | None = None,
    add_files: list[tuple[str, Path]] | None = None,
    atlas_builds: list[tuple[str, Path, Path]] | None = None,
) -> int:
    manifest_path = source_dir / MANIFEST_NAME
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("format") != "MHGU ARC" or manifest.get("version") != GU_ARC_VERSION:
        raise ValueError("Manifest bukan arsip MHGU ARC v0x11.")
    if (replace_entry is None) != (replacement_mod is None):
        raise ValueError("replace_entry dan replacement_mod harus digunakan berpasangan.")
    replacement_payloads: dict[tuple[str, int], bytes] = {}
    replacement_sources: dict[tuple[str, int], Path] = {}
    if replace_entry is not None and replacement_mod is not None:
        key = (
            _safe_relative_path(replace_entry).as_posix(),
            EXTENSION_TYPES[".mod"],
        )
        replacement_payload = replacement_mod.read_bytes()
        parse_mod(replacement_payload)
        replacement_payloads[key] = replacement_payload
        replacement_sources[key] = replacement_mod.resolve()
    for entry_path, replacement_file in replace_files or []:
        extension = replacement_file.suffix.lower()
        type_hash = EXTENSION_TYPES.get(extension)
        if type_hash is None:
            raise ValueError(f"Tipe file pengganti belum didukung: {replacement_file}")
        key = (_safe_relative_path(entry_path).as_posix(), type_hash)
        if key in replacement_payloads:
            raise ValueError(f"Entry ARC memiliki lebih dari satu file pengganti: {entry_path}")
        payload = replacement_file.read_bytes()
        if extension == ".mod":
            parse_mod(payload)
        elif extension == ".tex":
            parse_tex(payload)
        elif extension == ".mrl":
            parse_mrl(payload)
        replacement_payloads[key] = payload
        replacement_sources[key] = replacement_file.resolve()
    atlas_summaries = _prepare_shared_texture_atlases(
        source_dir,
        atlas_builds or [],
        replacement_payloads,
        replacement_sources,
    )
    for summary in atlas_summaries:
        print(summary)
    added_entries = []
    added_keys = set()
    for entry_path, added_file in add_files or []:
        extension = added_file.suffix.lower()
        type_hash = EXTENSION_TYPES.get(extension)
        if type_hash is None:
            raise ValueError(f"Tipe file tambahan belum didukung: {added_file}")
        normalized_name = _safe_relative_path(entry_path).as_posix()
        key = (normalized_name, type_hash)
        if key in added_keys or key in replacement_payloads:
            raise ValueError(f"Entry ARC memiliki lebih dari satu file tambahan: {entry_path}")
        payload = added_file.read_bytes()
        if extension == ".tex":
            parse_tex(payload)
        elif extension == ".mod":
            parse_mod(payload)
        elif extension == ".mrl":
            parse_mrl(payload)
        added_keys.add(key)
        added_entries.append((normalized_name, type_hash, 2, payload))
    records = manifest.get("entries")
    if not isinstance(records, list) or not records:
        raise ValueError("Manifest ARC tidak memiliki entry.")
    entries = []
    seen = set()
    replacement_counts = {key: 0 for key in replacement_payloads}
    for record in records:
        name = str(record["path"])
        normalized_name = _safe_relative_path(name).as_posix()
        rel = _safe_relative_path(str(record["file"]))
        type_hash = int(record["type_hash"])
        flags = int(record["flags"])
        key = (normalized_name, type_hash)
        if key in seen:
            raise ValueError(f"Entry ARC duplikat: {name} 0x{type_hash:08x}")
        seen.add(key)
        replacement_key = key
        if replacement_key in replacement_payloads:
            payload = replacement_payloads[replacement_key]
            replacement_counts[replacement_key] += 1
        else:
            payload = (source_dir / rel).read_bytes()
        entries.append((name, type_hash, flags, payload))
    duplicate_additions = [
        (name, type_hash)
        for name, type_hash, _, _ in added_entries
        if (name, type_hash) in seen
    ]
    if duplicate_additions:
        raise ValueError(f"Entry tambahan ARC sudah ada: {duplicate_additions}")
    entries.extend(
        (arc_entry_name(name), type_hash, flags, payload)
        for name, type_hash, flags, payload in added_entries
    )
    problems = audit_arc_texture_names(entries)
    if problems:
        raise ValueError("Nama entri TEX di ARC tidak cocok dengan MRL:\n" + "\n".join(problems))
    unmatched = [key for key, count in replacement_counts.items() if count != 1]
    if unmatched:
        raise ValueError(
            "Setiap file pengganti harus cocok tepat satu entry ARC; "
            f"entry yang tidak cocok/duplikat: {unmatched}"
        )
    _atomic_write(destination, _build_gu_arc(entries), force=force)
    return len(entries)


def parse_mrl(data: bytes) -> dict[str, object]:
    if len(data) < MRL_TEXTURE_TABLE_OFFSET or data[:4] != MRL_MAGIC:
        raise ValueError("Bukan MRL yang dikenali atau header terpotong.")
    version, material_count, texture_count = struct.unpack_from("<III", data, 4)
    if version != MRL_VERSION:
        raise ValueError(f"Versi MRL 0x{version:x} belum didukung; hanya 0x22.")

    texture_names_end = struct.unpack_from("<I", data, 0x18)[0]
    expected_names_end = (
        MRL_TEXTURE_TABLE_OFFSET
        + texture_count * MRL_TEXTURE_RECORD_SIZE
        - (MRL_TEXTURE_RECORD_SIZE - MRL_TEXTURE_NAME_SIZE)
    )
    if texture_names_end != expected_names_end:
        raise ValueError("Offset tabel nama tekstur MRL tidak cocok dengan versi 0x22.")
    table_end = MRL_TEXTURE_TABLE_OFFSET + texture_count * MRL_TEXTURE_RECORD_SIZE
    if table_end > len(data):
        raise ValueError("Tabel tekstur MRL terpotong.")

    texture_paths = []
    for index in range(texture_count):
        start = MRL_TEXTURE_TABLE_OFFSET + index * MRL_TEXTURE_RECORD_SIZE
        raw_name = data[start:start + MRL_TEXTURE_NAME_SIZE]
        name = raw_name.split(b"\0", 1)[0]
        if not name:
            raise ValueError(f"Nama tekstur MRL ke-{index} kosong.")
        texture_paths.append(name.decode("ascii"))

    return {
        "version": version,
        "materials": material_count,
        "textures": texture_count,
        "texture_paths": texture_paths,
    }


MOD_MATERIAL_RECORD_SIZE = 0x80


def mod_material_names(data: bytes) -> list[bytes]:
    """Nama material pada tabel material MOD (record 0x80 byte, string berakhir NUL)."""
    if len(data) < 0x40:
        raise ValueError("Header MOD terpotong.")
    count = struct.unpack_from("<H", data, 10)[0]
    materials_offset = struct.unpack_from("<I", data, 0x2C)[0]
    if materials_offset + count * MOD_MATERIAL_RECORD_SIZE > len(data):
        raise ValueError("Tabel material MOD terpotong.")
    return [
        data[
            materials_offset + index * MOD_MATERIAL_RECORD_SIZE:
            materials_offset + (index + 1) * MOD_MATERIAL_RECORD_SIZE
        ].split(b"\0", 1)[0]
        for index in range(count)
    ]


def mrl_material_name_hash(name: bytes) -> int:
    """Hash yang disimpan MRL di kata ke-1 record material: ``~crc32(nama)``."""
    return (~zlib.crc32(name)) & 0xFFFFFFFF


def mod_to_mrl_material_map(mod_data: bytes, mrl_data: bytes) -> list[int] | None:
    """Indeks material MOD -> indeks record material MRL, lewat hash nama.

    Game menautkan material mesh ke MRL dengan nama, bukan dengan urutan; urutan tabel
    MOD dan record MRL bisa berbeda. Mengembalikan None bila tidak bisa dipetakan
    satu-satu.
    """
    names = mod_material_names(mod_data)
    info = parse_mrl(mrl_data)
    materials_offset = struct.unpack_from("<I", mrl_data, 0x18)[0]
    hashes = [
        struct.unpack_from("<I", mrl_data, materials_offset + index * 60 + 4)[0]
        for index in range(int(info["materials"]))
    ]
    if len(names) != len(hashes):
        return None
    mapping = []
    for name in names:
        matches = [index for index, value in enumerate(hashes) if value == mrl_material_name_hash(name)]
        if len(matches) != 1:
            return None
        mapping.append(matches[0])
    return mapping if sorted(mapping) == list(range(len(hashes))) else None


def _find_mrl_descriptors(
    data: bytes | bytearray,
    parameter_offset: int,
    descriptor_count: int,
    descriptor_type: int,
    record: int,
) -> list[int]:
    offsets = []
    for descriptor_index in range(descriptor_count):
        descriptor_offset = parameter_offset + descriptor_index * 12
        found_type, _, found_record = struct.unpack_from("<III", data, descriptor_offset)
        if found_type == descriptor_type and found_record == record:
            offsets.append(descriptor_offset)
    return offsets


def read_mrl_material_states(data: bytes) -> list[dict[str, object]]:
    """Baca state render dan slot tekstur tiap material MRL weapon.

    ``render_class``: ``opaque``; ``alpha`` (mode transparansi ALPHA dengan state blend
    standar, mis. varian ``XfBA_*``); ``blend`` (persis state yang ditulis
    ``make_mrl_transparent``). Material alpha/blend digambar di pass transparan: tanpa
    bayangan dan tanpa pencahayaan opaque biasa. ``is_blend`` setara ``render_class == blend``. ``albedo_slot`` dan ``mask_slot`` adalah indeks TEX
    1-based (0 = tidak dipakai, None = descriptor tidak ada / layout tidak dikenal).
    """
    info = parse_mrl(data)
    materials_offset = struct.unpack_from("<I", data, 0x18)[0]
    if materials_offset + int(info["materials"]) * 60 > len(data):
        raise ValueError("Tabel material MRL terpotong.")
    states: list[dict[str, object]] = []
    for material_index in range(int(info["materials"])):
        words = struct.unpack_from("<15I", data, materials_offset + material_index * 60)
        state: dict[str, object] = {
            "index": material_index,
            "blend_state": words[3],
            "depth_state": words[4],
            "flags": words[7],
            "transparency": None,
            "albedo_slot": None,
            "mask_slot": None,
            "weapon_layout": False,
            "is_blend": False,
            "render_class": "opaque",
        }
        parameter_size, descriptor_count, parameter_offset = words[2], words[6] & 0xFFF, words[13]
        if (
            parameter_size == MRL_WEAPON_PARAMETER_SIZE
            and descriptor_count == MRL_WEAPON_DESCRIPTOR_COUNT
            and parameter_offset + parameter_size <= len(data)
        ):
            state["weapon_layout"] = True
            for descriptor_index in range(descriptor_count):
                descriptor_type, value, record = struct.unpack_from(
                    "<III", data, parameter_offset + descriptor_index * 12
                )
                if (
                    descriptor_type == MRL_WEAPON_ALBEDO_DESCRIPTOR_TYPE
                    and record == MRL_WEAPON_ALBEDO_DESCRIPTOR_RECORD
                ):
                    state["albedo_slot"] = value
                elif (
                    descriptor_type == MRL_WEAPON_MASK_DESCRIPTOR_TYPE
                    and record == MRL_WEAPON_MASK_DESCRIPTOR_RECORD
                ):
                    state["mask_slot"] = value
                elif descriptor_type & 0xF == 0 and record == MRL_TRANSPARENCY_RECORD:
                    state["transparency"] = value
            state["is_blend"] = (
                words[3] == MRL_BLEND_STATE
                and words[4] == MRL_BLEND_DEPTH_STATE
                and words[7] == MRL_BLEND_FLAGS
                and state["transparency"] == MRL_TRANSPARENCY_ALPHA
            )
            if state["is_blend"]:
                state["render_class"] = "blend"
            elif state["transparency"] == MRL_TRANSPARENCY_ALPHA:
                state["render_class"] = "alpha"
        states.append(state)
    return states


def replace_mrl_texture_path(data: bytes, old_path: str, new_path: str) -> bytes:
    info = parse_mrl(data)
    try:
        old_name = old_path.encode("ascii")
        new_name = new_path.encode("ascii")
    except UnicodeEncodeError as error:
        raise ValueError("Path tekstur MRL harus ASCII.") from error
    if not old_name or b"\0" in old_name or b"\0" in new_name:
        raise ValueError("Path tekstur MRL kosong atau mengandung NUL.")
    if len(new_name) > MRL_TEXTURE_NAME_SIZE:
        raise ValueError("Path tekstur baru lebih panjang dari field nama MRL.")

    matches = [
        index for index, path in enumerate(info["texture_paths"])
        if path == old_path
    ]
    if len(matches) != 1:
        raise ValueError(
            f"Path tekstur MRL harus cocok tepat satu kali; ditemukan {len(matches)}."
        )
    if any(
        index != matches[0] and path.casefold() == new_path.casefold()
        for index, path in enumerate(info["texture_paths"])
    ):
        raise ValueError(f"Path tekstur baru sudah digunakan MRL: {new_path}")
    start = (
        MRL_TEXTURE_TABLE_OFFSET
        + matches[0] * MRL_TEXTURE_RECORD_SIZE
    )
    output = bytearray(data)
    output[start:start + MRL_TEXTURE_NAME_SIZE] = new_name.ljust(
        MRL_TEXTURE_NAME_SIZE, b"\0"
    )
    return bytes(output)


def append_mrl_textures(
    data: bytes,
    texture_paths: list[str],
    material_texture_indices: dict[int, int],
    material_mask_texture_indices: dict[int, int] | None = None,
) -> bytes:
    """Tambahkan TEX ke MRL dan ikat ke material.

    ``material_texture_indices`` mengisi slot albedo; ``material_mask_texture_indices``
    mengisi slot A (``0x385DCDC3``). Nilai keduanya adalah indeks di ``texture_paths``.
    """
    info = parse_mrl(data)
    material_mask_texture_indices = material_mask_texture_indices or {}
    if not texture_paths:
        if material_texture_indices or material_mask_texture_indices:
            raise ValueError("Binding material tidak dapat memakai daftar TEX kosong.")
        return data

    if struct.unpack_from("<I", data, 0x1C)[0] != EXTENSION_TYPES[".tex"]:
        raise ValueError("Jenis resource TEX pada MRL template tidak didukung.")
    encoded_paths = []
    for path in texture_paths:
        try:
            encoded = path.encode("ascii")
        except UnicodeEncodeError as error:
            raise ValueError("Path TEX MRL harus ASCII.") from error
        if not encoded or b"\0" in encoded or len(encoded) > MRL_TEXTURE_NAME_SIZE:
            raise ValueError(f"Path TEX MRL kosong, mengandung NUL, atau terlalu panjang: {path!r}")
        encoded_paths.append(encoded)

    existing_paths = {path.casefold() for path in info["texture_paths"]}
    normalized_new_paths = [path.casefold() for path in texture_paths]
    if len(set(normalized_new_paths)) != len(normalized_new_paths) or any(
        path in existing_paths for path in normalized_new_paths
    ):
        raise ValueError("Path TEX tambahan harus unik dan belum ada di MRL.")
    if int(info["textures"]) + len(texture_paths) > 0xFFFFFFFF:
        raise ValueError("Jumlah texture MRL melampaui batas uint32.")
    for bindings in (material_texture_indices, material_mask_texture_indices):
        for material_index, texture_index in bindings.items():
            if not 0 <= material_index < int(info["materials"]):
                raise ValueError(f"Indeks material MRL di luar rentang: {material_index}.")
            if not 0 <= texture_index < len(texture_paths):
                raise ValueError(f"Indeks TEX tambahan di luar rentang: {texture_index}.")

    materials_offset = struct.unpack_from("<I", data, 0x18)[0]
    insert_size = len(texture_paths) * MRL_TEXTURE_RECORD_SIZE
    output = bytearray(data[:materials_offset])
    texture_record_prefix = data[0x1C:0x28]
    for encoded_path in encoded_paths:
        output.extend(texture_record_prefix)
        output.extend(encoded_path.ljust(MRL_TEXTURE_NAME_SIZE, b"\0"))
    output.extend(data[materials_offset:])

    updated_materials_offset = materials_offset + insert_size
    struct.pack_into("<I", output, 0x0C, int(info["textures"]) + len(texture_paths))
    struct.pack_into("<I", output, 0x18, updated_materials_offset)
    for material_index in range(int(info["materials"])):
        record_offset = updated_materials_offset + material_index * 60
        words = struct.unpack_from("<15I", output, record_offset)
        for word_index in (12, 13, 14):
            value = words[word_index]
            if value and materials_offset <= value <= len(data):
                struct.pack_into("<I", output, record_offset + word_index * 4, value + insert_size)

    for material_index, texture_index in material_texture_indices.items():
        record_offset = updated_materials_offset + material_index * 60
        words = struct.unpack_from("<15I", output, record_offset)
        parameter_size = words[2]
        descriptor_count = words[6] & 0xFFF
        parameter_offset = words[13]
        if (
            parameter_size != MRL_WEAPON_PARAMETER_SIZE
            or descriptor_count != MRL_WEAPON_DESCRIPTOR_COUNT
            or parameter_offset + parameter_size > len(output)
        ):
            raise ValueError(
                f"Material MRL ke-{material_index} memakai layout weapon yang belum didukung."
            )
        matches = []
        for descriptor_index in range(descriptor_count):
            descriptor_offset = parameter_offset + descriptor_index * 12
            descriptor_type, _, record = struct.unpack_from("<III", output, descriptor_offset)
            if (
                descriptor_type == MRL_WEAPON_ALBEDO_DESCRIPTOR_TYPE
                and record == MRL_WEAPON_ALBEDO_DESCRIPTOR_RECORD
            ):
                matches.append(descriptor_offset)
        if len(matches) != 1:
            raise ValueError(
                f"Selector albedo MRL material {material_index} harus cocok tepat satu kali; "
                f"ditemukan {len(matches)}."
            )
        texture_slot = int(info["textures"]) + texture_index + 1
        struct.pack_into("<I", output, matches[0] + 4, texture_slot)

    for material_index, texture_index in material_mask_texture_indices.items():
        record_offset = updated_materials_offset + material_index * 60
        words = struct.unpack_from("<15I", output, record_offset)
        parameter_size = words[2]
        descriptor_count = words[6] & 0xFFF
        parameter_offset = words[13]
        if (
            parameter_size != MRL_WEAPON_PARAMETER_SIZE
            or descriptor_count != MRL_WEAPON_DESCRIPTOR_COUNT
            or parameter_offset + parameter_size > len(output)
        ):
            raise ValueError(
                f"Material MRL ke-{material_index} memakai layout weapon yang belum didukung."
            )
        matches = _find_mrl_descriptors(
            output,
            parameter_offset,
            descriptor_count,
            MRL_WEAPON_MASK_DESCRIPTOR_TYPE,
            MRL_WEAPON_MASK_DESCRIPTOR_RECORD,
        )
        if len(matches) != 1:
            raise ValueError(
                f"Selector slot A MRL material {material_index} harus cocok tepat satu kali; "
                f"ditemukan {len(matches)}."
            )
        texture_slot = int(info["textures"]) + texture_index + 1
        struct.pack_into("<I", output, matches[0] + 4, texture_slot)

    result = bytes(output)
    updated_info = parse_mrl(result)
    expected_paths = list(info["texture_paths"]) + texture_paths
    if (
        updated_info["textures"] != len(expected_paths)
        or updated_info["texture_paths"] != expected_paths
        or updated_info["materials"] != info["materials"]
    ):
        raise ValueError("Validasi tabel TEX MRL hasil penambahan gagal.")
    return result


def _allocate_mrl_albedo_slots(
    data: bytes,
    mod_material_names: list[bytes],
    mrl_to_mod: dict[int, int],
    material_texture_indices: dict[int, int],
) -> dict[int, int]:
    """Petakan tekstur albedo baru ke slot MRL asli yang tidak dipakai shader aktif."""
    info = parse_mrl(data)
    states = read_mrl_material_states(data)
    slot_limit = min(MRL_MAX_WEAPON_ALBEDO_SLOT, int(info["textures"]))
    reserved_slots: set[int] = set()
    preferred_slots: dict[int, list[int]] = {}
    materials_offset = struct.unpack_from("<I", data, 0x18)[0]

    for material_index, texture_index in material_texture_indices.items():
        if not 0 <= material_index < int(info["materials"]):
            raise ValueError(f"Indeks material MRL di luar rentang: {material_index}.")
        current_albedo = states[material_index]["albedo_slot"]
        if isinstance(current_albedo, int) and 1 <= current_albedo <= slot_limit:
            preferred_slots.setdefault(texture_index, []).append(current_albedo)

        mod_index = mrl_to_mod.get(material_index)
        if mod_index is None or not 0 <= mod_index < len(mod_material_names):
            raise ValueError(
                f"Material MRL {material_index} tidak dapat dipetakan ke material MOD."
            )
        has_a_map = mod_material_uses_a_map(mod_material_names[mod_index])
        words = struct.unpack_from(
            "<15I",
            data,
            materials_offset + material_index * 60,
        )
        parameter_offset = words[13]
        descriptor_count = words[6] & 0xFFF
        if (
            words[2] != MRL_WEAPON_PARAMETER_SIZE
            or descriptor_count != MRL_WEAPON_DESCRIPTOR_COUNT
            or parameter_offset + words[2] > len(data)
        ):
            raise ValueError(
                f"Material MRL ke-{material_index} memakai layout weapon yang belum didukung."
            )
        for descriptor_index in range(descriptor_count):
            descriptor_type, value, record = struct.unpack_from(
                "<III",
                data,
                parameter_offset + descriptor_index * 12,
            )
            if (
                descriptor_type == MRL_WEAPON_ALBEDO_DESCRIPTOR_TYPE
                and record == MRL_WEAPON_ALBEDO_DESCRIPTOR_RECORD
            ):
                continue
            if (
                descriptor_type == MRL_WEAPON_MASK_DESCRIPTOR_TYPE
                and record == MRL_WEAPON_MASK_DESCRIPTOR_RECORD
            ):
                if not has_a_map:
                    continue
            elif descriptor_type & 0xF != 0x3:
                continue
            if isinstance(value, int) and 1 <= value <= slot_limit:
                reserved_slots.add(value)

    available_slots = [
        slot for slot in range(1, slot_limit + 1)
        if slot not in reserved_slots
    ]
    texture_indices = list(dict.fromkeys(material_texture_indices.values()))
    assigned_slots: dict[int, int] = {}
    for texture_index in texture_indices:
        preferred = preferred_slots.get(texture_index, [])
        slot = next(
            (
                candidate for candidate in preferred
                if candidate in available_slots
                and candidate not in assigned_slots.values()
            ),
            None,
        )
        if slot is None:
            slot = next(
                (
                    candidate for candidate in available_slots
                    if candidate not in assigned_slots.values()
                ),
                None,
            )
        if slot is None:
            raise ValueError(
                "Tidak cukup slot albedo MRL yang kompatibel (1-3) untuk tekstur "
                f"sumber; diperlukan {len(texture_indices)}, tersedia "
                f"{len(available_slots)}. Kurangi jumlah gambar material atau pilih "
                "template dengan slot albedo terpisah."
            )
        assigned_slots[texture_index] = slot
    return assigned_slots


def _set_mrl_albedo_slots(
    data: bytes,
    material_texture_slots: dict[int, int],
) -> bytes:
    """Set selector albedo material ke slot tekstur MRL yang sudah ada."""
    info = parse_mrl(data)
    output = bytearray(data)
    materials_offset = struct.unpack_from("<I", output, 0x18)[0]
    for material_index, slot in material_texture_slots.items():
        if not 0 <= material_index < int(info["materials"]):
            raise ValueError(f"Indeks material MRL di luar rentang: {material_index}.")
        if not 1 <= slot <= int(info["textures"]):
            raise ValueError(f"Indeks slot MRL di luar rentang: {slot}.")
        words = struct.unpack_from(
            "<15I",
            output,
            materials_offset + material_index * 60,
        )
        parameter_offset = words[13]
        descriptor_count = words[6] & 0xFFF
        if (
            words[2] != MRL_WEAPON_PARAMETER_SIZE
            or descriptor_count != MRL_WEAPON_DESCRIPTOR_COUNT
            or parameter_offset + words[2] > len(output)
        ):
            raise ValueError(
                f"Material MRL ke-{material_index} memakai layout weapon yang belum didukung."
            )
        matches = _find_mrl_descriptors(
            output,
            parameter_offset,
            descriptor_count,
            MRL_WEAPON_ALBEDO_DESCRIPTOR_TYPE,
            MRL_WEAPON_ALBEDO_DESCRIPTOR_RECORD,
        )
        if len(matches) != 1:
            raise ValueError(
                f"Selector albedo MRL material {material_index} harus cocok tepat satu kali; "
                f"ditemukan {len(matches)}."
            )
        struct.pack_into(
            "<I",
            output,
            matches[0] + 4,
            slot,
        )

    result = bytes(output)
    updated_info = parse_mrl(result)
    if (
        updated_info["textures"] != info["textures"]
        or updated_info["texture_paths"] != info["texture_paths"]
        or updated_info["materials"] != info["materials"]
    ):
        raise ValueError("Validasi selector albedo MRL hasil remap gagal.")
    return result


def _bind_mrl_existing_albedo_slots(
    data: bytes,
    texture_paths: list[str],
    material_texture_indices: dict[int, int],
    texture_slots: dict[int, int],
) -> bytes:
    """Ganti path slot MRL tetap dan ikat albedo tanpa menambah indeks TEX."""
    info = parse_mrl(data)
    if not material_texture_indices:
        if texture_slots:
            raise ValueError("Slot albedo diberikan tanpa binding material.")
        return data
    if set(material_texture_indices.values()) != set(texture_slots):
        raise ValueError("Binding material tidak cocok dengan alokasi slot albedo.")
    if len(set(texture_slots.values())) != len(texture_slots):
        raise ValueError("Satu slot albedo MRL tidak dapat memuat dua tekstur berbeda.")

    output = data
    expected_paths = list(info["texture_paths"])
    for texture_index, slot in texture_slots.items():
        if not 0 <= texture_index < len(texture_paths):
            raise ValueError(f"Indeks TEX tambahan di luar rentang: {texture_index}.")
        if not 1 <= slot <= int(info["textures"]):
            raise ValueError(f"Indeks slot MRL di luar rentang: {slot}.")
        path_index = slot - 1
        output = replace_mrl_texture_path(
            output,
            expected_paths[path_index],
            texture_paths[texture_index],
        )
        expected_paths[path_index] = texture_paths[texture_index]

    material_texture_slots = {
        material_index: texture_slots[texture_index]
        for material_index, texture_index in material_texture_indices.items()
    }
    result = _set_mrl_albedo_slots(output, material_texture_slots)
    updated_info = parse_mrl(result)
    if (
        updated_info["textures"] != info["textures"]
        or updated_info["texture_paths"] != expected_paths
        or updated_info["materials"] != info["materials"]
    ):
        raise ValueError("Validasi binding slot MRL hasil remap gagal.")
    return result


def make_mrl_transparent(data: bytes) -> bytes:
    info = parse_mrl(data)
    shader_package_hash = struct.unpack_from("<I", data, 0x10)[0]
    if shader_package_hash != MRL_GU_SHADER_PACKAGE_HASH:
        raise ValueError(
            f"Shader package MRL 0x{shader_package_hash:08x} belum didukung."
        )

    material_count = int(info["materials"])
    materials_offset = struct.unpack_from("<I", data, 0x18)[0]
    if materials_offset + material_count * 60 > len(data):
        raise ValueError("Tabel material MRL terpotong.")

    output = bytearray(data)
    supported_blend_words = {0x62B2D186, 0x23BAF188, MRL_BLEND_STATE}
    supported_depth_words = {0xB81391B9, MRL_BLEND_DEPTH_STATE}
    supported_flags = {
        0x8C8A0000,
        0x8C800000,
        0x8D900000,
        0x8D901400,
        0x91900000,
        0x8D9C0000,
        MRL_BLEND_FLAGS,
    }

    def zero_float(
        data_offset: int,
        supported_values: tuple[float, ...],
        description: str,
    ) -> None:
        value = struct.unpack_from("<f", data, data_offset)[0]
        if not any(
            math.isclose(value, supported, rel_tol=0.0, abs_tol=1e-6)
            for supported in supported_values
        ):
            raise ValueError(
                f"Nilai {description} pada material MRL tidak cocok dengan layout yang didukung."
            )
        struct.pack_into("<f", output, data_offset, 0.0)

    for material_index in range(material_count):
        material_offset = materials_offset + material_index * 60
        words = struct.unpack_from("<15I", data, material_offset)
        parameter_size, descriptor_count = words[2], words[6] & 0xFFF
        parameter_offset = words[13]
        if (
            parameter_size != MRL_WEAPON_PARAMETER_SIZE
            or descriptor_count != MRL_WEAPON_DESCRIPTOR_COUNT
        ):
            raise ValueError(
                f"Material MRL ke-{material_index} memakai layout parameter yang belum didukung."
            )
        if parameter_offset + parameter_size > len(data):
            raise ValueError(f"Blok parameter MRL ke-{material_index} terpotong.")
        if (
            words[3] not in supported_blend_words
            or words[4] not in supported_depth_words
            or words[7] not in supported_flags
        ):
            raise ValueError(
                f"State material MRL ke-{material_index} tidak cocok dengan layout yang didukung."
            )

        transparency_descriptors = []
        for descriptor_index in range(descriptor_count):
            descriptor_offset = parameter_offset + descriptor_index * 12
            descriptor_type, value, record = struct.unpack_from(
                "<III", data, descriptor_offset
            )
            if descriptor_type & 0xF == 0 and record == MRL_TRANSPARENCY_RECORD:
                transparency_descriptors.append((descriptor_offset, value))
        if len(transparency_descriptors) != 1:
            raise ValueError(
                f"Material MRL ke-{material_index} tidak memiliki selector transparansi yang unik."
            )
        descriptor_offset, transparency_value = transparency_descriptors[0]
        if transparency_value not in (
            MRL_TRANSPARENCY_RECORD,
            MRL_TRANSPARENCY_ALPHA,
        ):
            raise ValueError(
                f"Selector transparansi MRL ke-{material_index} belum didukung."
            )
        struct.pack_into("<I", output, descriptor_offset + 4, MRL_TRANSPARENCY_ALPHA)

        struct.pack_into(
            "<III",
            output,
            material_offset + 12,
            MRL_BLEND_STATE,
            MRL_BLEND_DEPTH_STATE,
            words[5],
        )
        struct.pack_into("<I", output, material_offset + 28, MRL_BLEND_FLAGS)

        for relative_offset in MRL_SPECULAR_COLOR_OFFSETS:
            zero_float(
                parameter_offset + relative_offset,
                (0.0, 0.5, 1.0),
                "specular",
            )
        for relative_offset in MRL_REFLECTION_COLOR_OFFSETS:
            zero_float(
                parameter_offset + relative_offset,
                (0.0, 0.4),
                "refleksi",
            )

    transparent = bytes(output)
    parse_mrl(transparent)
    return transparent


def parse_tex(data: bytes) -> dict[str, object]:
    if len(data) < 20:
        raise ValueError("Header TEX terpotong.")
    magic, tier0, tier1, faces, fmt, depth = struct.unpack_from("<4sIIBBH", data, 0)
    if magic != TEX_MAGIC:
        raise ValueError("Bukan file TEX.")
    version = tier0 & 0xFF
    texture_type = tier0 >> 28
    mip_count = tier1 & 0x3F
    width = (tier1 >> 6) & 0x1FFF
    height = tier1 >> 19
    if version != TEX_VERSION_GU:
        raise ValueError(f"Versi TEX 0x{version:02x} belum didukung; hanya GU 0xA0.")
    if texture_type != 2 or faces != 1 or depth != 1:
        raise ValueError("Hanya TEX 2D satu layer (type=2, faces=1, depth=1) yang didukung.")
    if fmt not in GU_TEXTURE_FORMATS:
        raise ValueError(f"Format TEX 0x{fmt:02x} belum didukung.")
    if not width or not height or not mip_count:
        raise ValueError("Dimensi atau jumlah mip TEX tidak valid.")
    data_size = struct.unpack_from("<I", data, 16)[0]
    offsets = list(struct.unpack_from(f"<{mip_count}I", data, 20))
    data_start = 20 + 4 * mip_count
    tex_data = data[data_start:data_start + data_size]
    if len(tex_data) != data_size:
        raise ValueError("Data TEX terpotong.")
    info = {
        "version": version,
        "unk0": (tier0 >> 8) & 0x3F,
        "unk1": (tier0 >> 14) & 0x3FFF,
        "type": texture_type,
        "mips": mip_count,
        "width": width,
        "height": height,
        "faces": faces,
        "format": fmt,
        "depth": depth,
        "offsets": offsets,
        "data": tex_data,
        "data_size": data_size,
    }
    layouts = tex_layout(width, height, mip_count, GU_TEXTURE_FORMATS[fmt][0])
    if [layout[4] for layout in layouts] != offsets:
        raise ValueError("Offset mip TEX tidak cocok dengan layout block-linear yang didukung.")
    if layouts[-1][4] + layouts[-1][5] > data_size:
        raise ValueError("Data mip TEX terpotong.")
    return info


def _ceil_div(value: int, divisor: int) -> int:
    return (value + divisor - 1) // divisor


def _pow2_up(value: int) -> int:
    result = 1
    while result < value:
        result <<= 1
    return result


def _block_height_log2(height_blocks: int) -> int:
    return min(4, _pow2_up(_ceil_div(height_blocks, 8)).bit_length() - 1)


def _mip_block_height(base_log2: int, height_blocks: int) -> int:
    level = base_log2
    while level > 0 and height_blocks <= (8 << level) // 2:
        level -= 1
    return 1 << level


def tex_layout(width: int, height: int, mip_count: int, fmt_name: str) -> list[tuple[int, ...]]:
    block_bytes = 4 if fmt_name == "rgba8" else GU_TEXTURE_FORMATS[GU_TEXTURE_FORMAT_IDS[fmt_name]][1]
    if fmt_name == "rgba8":
        element_width, element_height = width, height
    else:
        element_width, element_height = _ceil_div(width, 4), _ceil_div(height, 4)
    base_log2 = _block_height_log2(element_height)
    layouts = []
    cursor = 0
    for mip in range(mip_count):
        mip_width = max(1, width >> mip)
        mip_height = max(1, height >> mip)
        if fmt_name == "rgba8":
            element_w, element_h = mip_width, mip_height
        else:
            element_w, element_h = _ceil_div(mip_width, 4), _ceil_div(mip_height, 4)
        bh = _mip_block_height(base_log2, element_h)
        size = _ceil_div(element_w * block_bytes, 64) * 64
        size *= _ceil_div(element_h, 8 * bh) * 8 * bh
        layouts.append((element_w, element_h, block_bytes, bh, cursor, size))
        cursor += size
    return layouts


def _block_linear_offsets(width: int, height: int, bytes_per_element: int, block_height: int) -> np.ndarray:
    x_bytes = np.arange(width, dtype=np.int64)[None, :] * bytes_per_element
    y = np.arange(height, dtype=np.int64)[:, None]
    gob_width = _ceil_div(width * bytes_per_element, 64)
    gob = (
        (y // (8 * block_height)) * gob_width * block_height * 512
        + (x_bytes // 64) * block_height * 512
        + ((y % (8 * block_height)) // 8) * 512
    )
    return (
        gob
        + ((x_bytes % 64) // 32) * 256
        + ((y % 8) // 2) * 64
        + ((x_bytes % 32) // 16) * 32
        + (y % 2) * 16
        + (x_bytes % 16)
    )


def _deswizzle(data: bytes, width: int, height: int, bpe: int, block_height: int) -> np.ndarray:
    offsets = _block_linear_offsets(width, height, bpe, block_height)
    raw = np.frombuffer(data, dtype=np.uint8)
    if offsets.size and int(offsets.max()) + bpe > len(raw):
        raise ValueError("Mip block-linear TEX terpotong.")
    return raw[offsets[..., None] + np.arange(bpe, dtype=np.int64)]


def _swizzle(elements: np.ndarray, block_height: int) -> bytes:
    height, width, bpe = elements.shape
    offsets = _block_linear_offsets(width, height, bpe, block_height)
    output_size = _ceil_div(width * bpe, 64) * 64
    output_size *= _ceil_div(height, 8 * block_height) * 8 * block_height
    output = np.zeros(output_size, dtype=np.uint8)
    output[offsets[..., None] + np.arange(bpe, dtype=np.int64)] = elements
    return output.tobytes()


def _rgb565_to_rgb(value: np.ndarray) -> np.ndarray:
    value = value.astype(np.int32)
    red = (value >> 11) & 31
    green = (value >> 5) & 63
    blue = value & 31
    return np.stack(
        ((red << 3) | (red >> 2), (green << 2) | (green >> 4), (blue << 3) | (blue >> 2)),
        axis=-1,
    ).astype(np.uint8)


def _bc1_decode(blocks: np.ndarray, force_four_color: bool = False) -> np.ndarray:
    first = blocks[:, 0].astype(np.uint16) | (blocks[:, 1].astype(np.uint16) << 8)
    second = blocks[:, 2].astype(np.uint16) | (blocks[:, 3].astype(np.uint16) << 8)
    c0, c1 = _rgb565_to_rgb(first), _rgb565_to_rgb(second)
    four = (first > second) | force_four_color
    p2 = np.where(four[:, None], (2 * c0.astype(np.int32) + c1) // 3,
                  (c0.astype(np.int32) + c1) // 2)
    p3 = np.where(four[:, None], (c0.astype(np.int32) + 2 * c1) // 3, 0)
    palette = np.stack((c0, c1, p2.astype(np.uint8), p3.astype(np.uint8)), axis=1)
    alpha = np.stack((
        np.full(len(blocks), 255, dtype=np.uint8),
        np.full(len(blocks), 255, dtype=np.uint8),
        np.full(len(blocks), 255, dtype=np.uint8),
        np.where(four, 255, 0).astype(np.uint8),
    ), axis=1)
    bits = np.frombuffer(blocks[:, 4:8].copy().tobytes(), dtype="<u4").reshape(-1, 1)
    result = np.empty((len(blocks), 16, 4), dtype=np.uint8)
    block_ids = np.arange(len(blocks))
    for pixel in range(16):
        index = ((bits[:, 0] >> (2 * pixel)) & 3).astype(np.int64)
        result[:, pixel, :3] = palette[block_ids, index]
        result[:, pixel, 3] = alpha[block_ids, index]
    return result


def _bc4_decode(blocks: np.ndarray) -> np.ndarray:
    first = blocks[:, 0].astype(np.int32)
    second = blocks[:, 1].astype(np.int32)
    palette = np.zeros((len(blocks), 8), dtype=np.int32)
    palette[:, 0], palette[:, 1] = first, second
    first_larger = first > second
    for index in range(1, 7):
        palette[:, index + 1] = np.where(
            first_larger,
            ((7 - index) * first + index * second) // 7,
            ((5 - index) * first + index * second) // 5,
        )
    palette[:, 6] = np.where(first_larger, palette[:, 6], 0)
    palette[:, 7] = np.where(first_larger, palette[:, 7], 255)
    packed = np.zeros(len(blocks), dtype=np.uint64)
    for index in range(6):
        packed |= blocks[:, index + 2].astype(np.uint64) << np.uint64(index * 8)
    result = np.empty((len(blocks), 16), dtype=np.uint8)
    block_ids = np.arange(len(blocks))
    for pixel in range(16):
        index = ((packed >> np.uint64(pixel * 3)) & np.uint64(7)).astype(np.int64)
        result[:, pixel] = palette[block_ids, index].astype(np.uint8)
    return result


def _decode_blocks(blocks: np.ndarray, fmt_name: str) -> np.ndarray:
    if fmt_name in ("bc1", "bc3"):
        color_blocks = blocks[:, 8:16] if fmt_name == "bc3" else blocks
        color = _bc1_decode(color_blocks, force_four_color=(fmt_name == "bc3"))
        if fmt_name == "bc1":
            return color
        alpha = _bc4_decode(blocks[:, :8])
        color[:, :, 3] = alpha
        return color
    if fmt_name == "bc4":
        gray = _bc4_decode(blocks[:, :8])
        return np.stack((gray, gray, gray, np.full_like(gray, 255)), axis=-1)
    if fmt_name == "bc5":
        red = _bc4_decode(blocks[:, :8])
        green = _bc4_decode(blocks[:, 8:16])
        return np.stack((red, green, np.zeros_like(red), np.full_like(red, 255)), axis=-1)
    raise ValueError(f"Format blok tidak dikenal: {fmt_name}")


def decode_tex_mip(tex: dict[str, object], mip: int = 0) -> np.ndarray:
    mip_count = int(tex["mips"])
    if not 0 <= mip < mip_count:
        raise ValueError(f"Mip harus di antara 0 dan {mip_count - 1}.")
    width, height = int(tex["width"]), int(tex["height"])
    fmt_id = int(tex["format"])
    fmt_name, bpe = GU_TEXTURE_FORMATS[fmt_id]
    layout = tex_layout(width, height, mip_count, fmt_name)[mip]
    element_w, element_h, _, bh, offset, size = layout
    raw = bytes(tex["data"])[offset:offset + size]
    elements = _deswizzle(raw, element_w, element_h, bpe, bh)
    pixel_w, pixel_h = max(1, width >> mip), max(1, height >> mip)
    if fmt_name == "rgba8":
        return elements[:pixel_h, :pixel_w].copy()
    blocks = elements.reshape(-1, bpe)
    decoded = _decode_blocks(blocks, fmt_name)
    image = decoded.reshape(element_h, element_w, 4, 4, 4)
    image = image.transpose(0, 2, 1, 3, 4).reshape(element_h * 4, element_w * 4, 4)
    return image[:pixel_h, :pixel_w].copy()


def _to_blocks(image: np.ndarray) -> np.ndarray:
    height, width = image.shape[:2]
    padded_h, padded_w = _ceil_div(height, 4) * 4, _ceil_div(width, 4) * 4
    if padded_h != height or padded_w != width:
        pad_h, pad_w = padded_h - height, padded_w - width
        image = np.pad(image, ((0, pad_h), (0, pad_w), (0, 0)), mode="edge")
    return image.reshape(padded_h // 4, 4, padded_w // 4, 4, image.shape[-1]).transpose(
        0, 2, 1, 3, 4
    ).reshape(-1, 4, 4, image.shape[-1])


def _rgb_to_565(colors: np.ndarray) -> np.ndarray:
    colors = colors.astype(np.uint16)
    return ((colors[..., 0] >> 3) << 11) | ((colors[..., 1] >> 2) << 5) | (colors[..., 2] >> 3)


def _bc1_encode(blocks: np.ndarray, keep_alpha: bool = True) -> np.ndarray:
    result = np.zeros((len(blocks), 8), dtype=np.uint8)
    for block_index, block in enumerate(blocks):
        colors = block[:, :, :3].reshape(-1, 3).astype(np.int32)
        alphas = block[:, :, 3].reshape(-1)
        transparent = keep_alpha and bool(np.any(alphas < 128))
        opaque = colors[alphas >= 128] if transparent else colors
        if not len(opaque):
            opaque = colors
        low = opaque.min(axis=0).astype(np.uint8)
        high = opaque.max(axis=0).astype(np.uint8)
        c0, c1 = int(_rgb_to_565(high)), int(_rgb_to_565(low))
        if transparent:
            if c0 > c1:
                c0, c1 = c1, c0
        else:
            if c0 < c1:
                c0, c1 = c1, c0
            if c0 == c1 and c0 < 0xFFFF:
                c0 += 1
        endpoints = _rgb565_to_rgb(np.array([c0, c1], dtype=np.uint16))
        p0, p1 = endpoints
        if transparent:
            palette = np.stack((p0, p1, ((p0.astype(np.int32) + p1) // 2).astype(np.uint8)))
            opaque_indices = np.argmin(
                ((colors[:, None, :] - palette[None, :, :].astype(np.int32)) ** 2).sum(axis=2),
                axis=1,
            )
            indices = np.where(alphas < 128, 3, opaque_indices)
        else:
            palette = np.stack((
                p0,
                p1,
                ((2 * p0.astype(np.int32) + p1) // 3).astype(np.uint8),
                ((p0.astype(np.int32) + 2 * p1) // 3).astype(np.uint8),
            ))
            indices = np.argmin(
                ((colors[:, None, :] - palette[None, :, :].astype(np.int32)) ** 2).sum(axis=2),
                axis=1,
            )
        packed_indices = sum(int(value) << (2 * i) for i, value in enumerate(indices))
        result[block_index, :4] = np.frombuffer(struct.pack("<HH", c0, c1), dtype=np.uint8)
        result[block_index, 4:] = np.frombuffer(struct.pack("<I", packed_indices), dtype=np.uint8)
    return result


def _bc4_encode(channels: np.ndarray) -> np.ndarray:
    result = np.zeros((len(channels), 8), dtype=np.uint8)
    for block_index, block in enumerate(channels):
        values = block.reshape(-1).astype(np.int32)
        first, second = int(values.max()), int(values.min())
        palette = [first, second]
        if first > second:
            palette.extend(((7 - i) * first + i * second) // 7 for i in range(1, 7))
        else:
            palette.extend(((5 - i) * first + i * second) // 5 for i in range(1, 5))
            palette.extend((0, 255))
        palette_array = np.array(palette, dtype=np.int32)
        indices = np.abs(values[:, None] - palette_array[None, :]).argmin(axis=1)
        packed = sum(int(value) << (3 * i) for i, value in enumerate(indices))
        result[block_index, 0:2] = (first, second)
        result[block_index, 2:8] = np.frombuffer(packed.to_bytes(6, "little"), dtype=np.uint8)
    return result


def _encode_blocks(image: np.ndarray, fmt_name: str) -> np.ndarray:
    blocks = _to_blocks(image)
    if fmt_name == "bc1":
        return _bc1_encode(blocks)
    if fmt_name == "bc3":
        alpha = _bc4_encode(blocks[:, :, :, 3])
        color = _bc1_encode(blocks, keep_alpha=False)
        return np.concatenate((alpha, color), axis=1)
    if fmt_name == "bc4":
        return _bc4_encode(blocks[:, :, :, 0])
    if fmt_name == "bc5":
        return np.concatenate((
            _bc4_encode(blocks[:, :, :, 0]),
            _bc4_encode(blocks[:, :, :, 1]),
        ), axis=1)
    raise ValueError(f"Format blok tidak dikenal: {fmt_name}")


def _make_mip_images(base: np.ndarray, mip_count: int) -> list[np.ndarray]:
    images = [base]
    for mip in range(1, mip_count):
        previous = Image.fromarray(images[-1], mode="RGBA")
        new_size = (max(1, base.shape[1] >> mip), max(1, base.shape[0] >> mip))
        images.append(np.asarray(previous.resize(new_size, Image.Resampling.BOX), dtype=np.uint8))
    return images


def encode_tex_image(
    image_path: Path,
    template_path: Path,
    grayscale: bool = False,
    compression: str = "template",
    max_dimension: int | None = None,
) -> bytes:
    """Encode gambar ke TEX; format dan flag mengikuti ``template_path``.

    ``grayscale=True`` memakai luminance sebagai R/G/B, sehingga format satu channel
    (BC4) yang membaca channel merah mendapat nilai yang benar dari gambar berwarna.
    ``compression`` dapat memilih format template, BC1/BC3, atau BC1 untuk gambar
    opaque dan BC3 untuk gambar dengan alpha. ``max_dimension`` membatasi sisi terpanjang.
    """
    with Image.open(image_path) as source:
        converted = source.convert("L").convert("RGBA") if grayscale else source.convert("RGBA")
        rgba = np.asarray(converted, dtype=np.uint8)
    return encode_tex_rgba(
        rgba,
        template_path,
        compression=compression,
        max_dimension=max_dimension,
    )


def encode_tex_rgba(
    rgba: np.ndarray,
    template_path: Path,
    compression: str = "template",
    max_dimension: int | None = None,
) -> bytes:
    template = parse_tex(template_path.read_bytes())
    if rgba.ndim != 3 or rgba.shape[2] != 4 or rgba.dtype != np.uint8:
        raise ValueError("Array gambar TEX harus berbentuk (tinggi, lebar, 4) uint8.")
    width, height = int(rgba.shape[1]), int(rgba.shape[0])
    if not width or not height:
        raise ValueError("Dimensi gambar TEX harus lebih besar dari 0.")
    if compression not in ("template", "auto", "bc1", "bc3"):
        raise ValueError(f"Mode kompresi TEX tidak dikenal: {compression!r}.")
    if max_dimension is not None:
        if (
            isinstance(max_dimension, bool)
            or not isinstance(max_dimension, int)
            or not 1 <= max_dimension <= 0x1FFF
        ):
            raise ValueError("Dimensi maksimum TEX harus berada di antara 1 dan 8191.")
        longest_side = max(width, height)
        if longest_side > max_dimension:
            scale = max_dimension / longest_side
            width = max(1, int(round(width * scale)))
            height = max(1, int(round(height * scale)))
            rgba = np.asarray(
                Image.fromarray(rgba, mode="RGBA").resize(
                    (width, height),
                    Image.Resampling.LANCZOS,
                ),
                dtype=np.uint8,
            )
    if width > 0x1FFF or height > 0x1FFF:
        raise ValueError("Dimensi TEX harus berada di antara 1 dan 8191 piksel.")
    same_size = width == int(template["width"]) and height == int(template["height"])
    maximum_mips = max(width, height).bit_length()
    mip_count = min(int(template["mips"]), maximum_mips) if same_size else maximum_mips
    if compression == "auto":
        fmt_name = "bc3" if np.any(rgba[:, :, 3] < 255) else "bc1"
        fmt_id = GU_TEXTURE_FORMAT_IDS[fmt_name]
    elif compression in ("bc1", "bc3"):
        fmt_name = compression
        fmt_id = GU_TEXTURE_FORMAT_IDS[fmt_name]
    else:
        fmt_id = int(template["format"])
    fmt_name, bpe = GU_TEXTURE_FORMATS[fmt_id]
    layout = tex_layout(width, height, mip_count, fmt_name)
    mip_images = _make_mip_images(rgba, mip_count)
    data = bytearray()
    for image, (element_w, element_h, _, bh, offset, size) in zip(mip_images, layout):
        if len(data) != offset:
            raise ValueError("Offset mip internal tidak berurutan.")
        if fmt_name == "rgba8":
            elements = image
        else:
            elements = _encode_blocks(image, fmt_name).reshape(element_h, element_w, bpe)
        encoded = _swizzle(elements, bh)
        if len(encoded) != size:
            raise ValueError("Ukuran mip hasil encode tidak sesuai layout TEX.")
        data.extend(encoded)
    tier0 = (
        int(template["version"])
        | (int(template["unk0"]) << 8)
        | (int(template["unk1"]) << 14)
        | (int(template["type"]) << 28)
    )
    tier1 = mip_count | (width << 6) | (height << 19)
    header = struct.pack(
        "<4sIIBBH", TEX_MAGIC, tier0, tier1, int(template["faces"]), fmt_id, int(template["depth"])
    )
    header += struct.pack("<I", len(data))
    header += struct.pack(f"<{len(layout)}I", *(item[4] for item in layout))
    return header + data


def apply_tex_opacity(data: bytes, opacity: float) -> bytes:
    if not math.isfinite(opacity) or not 0.0 <= opacity <= 1.0:
        raise ValueError("Opasitas harus berupa angka antara 0 dan 1.")
    info = parse_tex(data)
    fmt_id = int(info["format"])
    if fmt_id not in (0x07, 0x17):
        raise ValueError(
            "Pengaturan alpha hanya mendukung TEX RGBA8 atau BC3; "
            "format BC1/BC4/BC5 tidak mendukung opasitas halus."
        )
    if opacity == 1.0:
        return data

    fmt_name, bytes_per_element = GU_TEXTURE_FORMATS[fmt_id]
    mip_count = int(info["mips"])
    layouts = tex_layout(
        int(info["width"]),
        int(info["height"]),
        mip_count,
        fmt_name,
    )
    tex_data = bytearray(bytes(info["data"]))
    for element_width, element_height, _, block_height, offset, size in layouts:
        elements = _deswizzle(
            bytes(tex_data[offset:offset + size]),
            element_width,
            element_height,
            bytes_per_element,
            block_height,
        )
        if fmt_name == "rgba8":
            elements[:, :, 3] = np.rint(
                elements[:, :, 3].astype(np.float32) * opacity
            ).astype(np.uint8)
        else:
            blocks = elements.reshape(-1, bytes_per_element)
            alpha = _bc4_decode(blocks[:, :8]).reshape(-1, 4, 4)
            scaled_alpha = np.rint(alpha.astype(np.float32) * opacity).astype(np.uint8)
            blocks[:, :8] = _bc4_encode(scaled_alpha)
            elements = blocks.reshape(element_height, element_width, bytes_per_element)
        tex_data[offset:offset + size] = _swizzle(elements, block_height)

    data_start = 20 + mip_count * 4
    result = data[:data_start] + bytes(tex_data)
    parse_tex(result)
    return result


def parse_mod(data: bytes) -> dict[str, object]:
    if len(data) < 0x40:
        raise ValueError("Header MOD terpotong.")
    magic, version, bone_count, mesh_count, material_count, vertex_count, index_count, edge_count = (
        struct.unpack_from("<4shHHHIII", data, 0)
    )
    if magic != MOD_MAGIC or (version & 0xFFFF) != 0xD4:
        raise ValueError("Hanya model MHGU MOD v0xD4 yang didukung.")
    vb_size, texture_count, group_count, bones_off, groups_off, materials_off, meshes_off, vb_off, ib_off, data_end = (
        struct.unpack_from("<10I", data, 0x18)
    )
    if data_end > len(data) or vb_off + vb_size > len(data) or ib_off + index_count * 2 > len(data):
        raise ValueError("Offset atau ukuran buffer MOD tidak valid.")
    local_matrices_off = bones_off + bone_count * 24
    absolute_matrices_off = local_matrices_off + bone_count * 64
    if absolute_matrices_off + bone_count * 64 > len(data):
        raise ValueError("Tabel skeleton MOD terpotong.")
    bones = []
    for index in range(bone_count):
        record_off = bones_off + index * 24
        record = data[record_off:record_off + 24]
        local = struct.unpack_from("<16f", data, local_matrices_off + index * 64)
        absolute = struct.unpack_from("<16f", data, absolute_matrices_off + index * 64)
        bones.append({
            "id": record[0],
            "parent": None if record[1] == 0xFF else record[1],
            "flags": struct.unpack_from("<H", record, 2)[0],
            "record_hex": record.hex(),
            "local_matrix": local,
            "absolute_matrix": absolute,
        })
    meshes = []
    for index in range(mesh_count):
        values = struct.unpack_from("<HHIIIIIIIIBBHHHI", data, meshes_off + index * 48)
        draw_mode, vertex_count_mesh, data0, data1 = values[:4]
        meshes.append({
            "id": index,
            "vertex_count": vertex_count_mesh,
            "group": data0 & 0xFFF,
            "material": (data0 >> 12) & 0xFFF,
            "lod": data0 >> 24,
            "draw_mode": draw_mode,
            "vertex_start": values[4],
            "stream_offset": values[5],
            "format": values[6],
            "index_start": values[7],
            "index_count": values[8],
            "stride": (data1 >> 16) & 0xFF,
            "weights": (data1 >> 3) & 0x1F,
            "primitive": (data1 >> 24) & 0x3F,
        })
    return {
        "version": version & 0xFFFF,
        "bones": bone_count,
        "bone_table": bones,
        "meshes": mesh_count,
        "materials": material_count,
        "vertices": vertex_count,
        "indices": index_count,
        "edges": edge_count,
        "groups": group_count,
        "texture_count": texture_count,
        "vb_size": vb_size,
        "bones_offset": bones_off,
        "groups_offset": groups_off,
        "materials_offset": materials_off,
        "meshes_offset": meshes_off,
        "vertex_buffer_offset": vb_off,
        "index_buffer_offset": ib_off,
        "data_end": data_end,
        "mesh_table": meshes,
    }


def disable_mod_meshes(data: bytes) -> bytes:
    info = parse_mod(data)
    meshes = info["mesh_table"]
    if not meshes:
        raise ValueError("MOD tidak memiliki mesh yang dapat dinonaktifkan.")
    output = bytearray(data)
    meshes_offset = int(info["meshes_offset"])
    for mesh in meshes:
        index_count_offset = meshes_offset + int(mesh["id"]) * 48 + 28
        struct.pack_into("<I", output, index_count_offset, 0)
    disabled = bytes(output)
    updated = parse_mod(disabled)
    if any(int(mesh["index_count"]) != 0 for mesh in updated["mesh_table"]):
        raise ValueError("Validasi MOD nonaktif gagal.")
    if len(disabled) != len(data) or int(updated["indices"]) != int(info["indices"]):
        raise ValueError("Ukuran atau header MOD berubah saat menonaktifkan mesh.")
    return disabled


def write_disabled_mod(
    source: Path,
    destination: Path,
    force: bool = False,
) -> int:
    output = disable_mod_meshes(source.read_bytes())
    _atomic_write(destination, output, force=force)
    return int(parse_mod(output)["meshes"])


def _position_transform(data: bytes, info: dict[str, object]) -> tuple[tuple[float, ...], tuple[float, ...]]:
    bone_count = int(info["bones"])
    if bone_count < 1:
        raise ValueError("MOD ini tidak memiliki skeleton untuk dekuantisasi posisi.")
    bone_offset = int(info["bones_offset"])
    local_offset = bone_offset + bone_count * 24
    absolute_offset = local_offset + bone_count * 64
    local = struct.unpack_from("<16f", data, local_offset)
    absolute = struct.unpack_from("<16f", data, absolute_offset)
    scales = tuple(
        math.sqrt(sum(absolute[row * 4 + col] ** 2 for col in range(3))) / 32767.0
        for row in range(3)
    )
    offsets = tuple(absolute[12 + axis] + local[12 + axis] for axis in range(3))
    if any(scale <= 0 or not math.isfinite(scale) for scale in scales):
        raise ValueError("Skala dekuantisasi MOD tidak valid.")
    return scales, offsets


def _adapt_position_quantization(
    data: bytes,
    info: dict[str, object],
    meshes: list[tuple[dict[str, object], int]],
) -> tuple[bytes, tuple[float, ...], tuple[float, ...]]:
    scales, offsets = _position_transform(data, info)
    minimum = np.full(3, np.inf, dtype=np.float64)
    maximum = np.full(3, -np.inf, dtype=np.float64)
    for mesh, _ in meshes:
        positions = np.asarray(mesh.get("positions"), dtype=np.float64)
        if (
            positions.ndim != 2
            or positions.shape[1] != 3
            or not np.isfinite(positions).all()
        ):
            raise ValueError(
                f"{mesh.get('name')}: posisi untuk kuantisasi tidak valid."
            )
        game_positions = positions[:, [0, 2, 1]] * (1.0, 1.0, -1.0)
        minimum = np.minimum(minimum, game_positions.min(axis=0))
        maximum = np.maximum(maximum, game_positions.max(axis=0))

    updated_scales = list(scales)
    updated_offsets = list(offsets)
    changed_axes = []
    for axis in range(3):
        quantized_min = round((minimum[axis] - offsets[axis]) / scales[axis])
        quantized_max = round((maximum[axis] - offsets[axis]) / scales[axis])
        if -32768 <= quantized_min and quantized_max <= 32767:
            continue
        updated_offsets[axis] = float((minimum[axis] + maximum[axis]) * 0.5)
        required_scale = (maximum[axis] - minimum[axis]) / (2.0 * 32760.0)
        updated_scales[axis] = max(scales[axis], required_scale)
        changed_axes.append(axis)

    if not changed_axes:
        return data, scales, offsets

    output = bytearray(data)
    bone_count = int(info["bones"])
    bones_offset = int(info["bones_offset"])
    local_offset = bones_offset + bone_count * 24
    absolute_offset = local_offset + bone_count * 64
    local = struct.unpack_from("<16f", output, local_offset)
    absolute = list(struct.unpack_from("<16f", output, absolute_offset))
    for axis in changed_axes:
        row_offset = axis * 4
        row_length = math.sqrt(sum(absolute[row_offset + col] ** 2 for col in range(3)))
        if row_length <= 0 or not math.isfinite(row_length):
            raise ValueError("Matriks root MOD tidak dapat mengatur kuantisasi posisi.")
        target_length = updated_scales[axis] * 32767.0
        factor = target_length / row_length
        for col in range(3):
            absolute[row_offset + col] *= factor
        absolute[12 + axis] = updated_offsets[axis] - local[12 + axis]
    struct.pack_into("<16f", output, absolute_offset, *absolute)

    adjusted_data = bytes(output)
    adjusted_info = parse_mod(adjusted_data)
    adjusted_scales, adjusted_offsets = _position_transform(adjusted_data, adjusted_info)
    quantized_min = np.rint((minimum - adjusted_offsets) / adjusted_scales)
    quantized_max = np.rint((maximum - adjusted_offsets) / adjusted_scales)
    if (
        np.any(quantized_min < -32768)
        or np.any(quantized_max > 32767)
    ):
        raise ValueError("Posisi placement tetap di luar rentang kuantisasi MOD.")
    return adjusted_data, adjusted_scales, adjusted_offsets


def decode_mod_positions(data: bytes) -> dict[str, list[list[float]]]:
    info = parse_mod(data)
    scales, offsets = _position_transform(data, info)
    output = {}
    vb_off = int(info["vertex_buffer_offset"])
    for mesh in info["mesh_table"]:
        mesh_id = int(mesh["id"])
        format_id = int(mesh["format"])
        stride = int(mesh["stride"])
        expected_stride = MOD_VERTEX_FORMATS.get(format_id)
        if expected_stride is None or stride != expected_stride:
            raise ValueError(
                f"Mesh_{mesh_id:03d}: format 0x{format_id:08x}/stride {stride} belum didukung."
            )
        start = vb_off + int(mesh["stream_offset"]) + int(mesh["vertex_start"]) * stride
        points = []
        for vertex in range(int(mesh["vertex_count"])):
            position = struct.unpack_from("<hhh", data, start + vertex * stride)
            game_pos = tuple(position[axis] * scales[axis] + offsets[axis] for axis in range(3))
            points.append([game_pos[0], -game_pos[2], game_pos[1]])
        output[f"Mesh_{mesh_id:03d}"] = points
    return output


def decode_mod_preview(data: bytes) -> list[dict[str, object]]:
    """Decode MOD mesh positions and triangle strips for a Blender reference scene."""
    info = parse_mod(data)
    positions = decode_mod_positions(data)
    index_buffer_offset = int(info["index_buffer_offset"])
    output = []
    for mesh in info["mesh_table"]:
        mesh_id = int(mesh["id"])
        index_count = int(mesh["index_count"])
        if not index_count:
            continue
        indices = struct.unpack_from(
            f"<{index_count}H",
            data,
            index_buffer_offset + int(mesh["index_start"]) * 2,
        )
        vertex_start = int(mesh["vertex_start"])
        vertex_count = int(mesh["vertex_count"])
        valid_local = all(0 <= value < vertex_count for value in indices if value != 0xFFFF)
        valid_absolute = all(
            vertex_start <= value < vertex_start + vertex_count
            for value in indices
            if value != 0xFFFF
        )
        if valid_absolute and vertex_start:
            indices = tuple(
                value - vertex_start if value != 0xFFFF else value
                for value in indices
            )
        elif not valid_local:
            raise ValueError(f"Mesh_{mesh_id:03d}: index di luar rentang vertex.")

        triangles = []
        strip = []
        strips = []
        for value in indices:
            if value == 0xFFFF:
                if strip:
                    strips.append(strip)
                    strip = []
            else:
                strip.append(value)
        if strip:
            strips.append(strip)
        for strip in strips:
            for index in range(2, len(strip)):
                if index & 1:
                    triangle = (strip[index - 1], strip[index - 2], strip[index])
                else:
                    triangle = (strip[index - 2], strip[index - 1], strip[index])
                if len(set(triangle)) == 3:
                    triangles.append(list(triangle))
        if not triangles:
            continue
        format_id = int(mesh["format"])
        stride = int(mesh["stride"])
        uvs = None
        normals = None
        if stride >= 11:
            vertex_start_offset = (
                int(info["vertex_buffer_offset"])
                + int(mesh["stream_offset"])
                + vertex_start * stride
            )
            decoded_normals = []
            for vertex_index in range(vertex_count):
                packed_normal = np.asarray(
                    struct.unpack_from(
                        "<3b",
                        data,
                        vertex_start_offset + vertex_index * stride + 8,
                    ),
                    dtype=np.float64,
                )
                normal = packed_normal[[0, 2, 1]] * (1.0, -1.0, 1.0)
                normal_length = float(np.linalg.norm(normal))
                if normal_length <= 1e-12 or not math.isfinite(normal_length):
                    decoded_normals = []
                    break
                decoded_normals.append((normal / normal_length).tolist())
            if decoded_normals:
                normals = decoded_normals
        uv_offset = MOD_PREVIEW_UV_OFFSETS.get(format_id)
        if uv_offset is not None:
            if stride < uv_offset + 4:
                raise ValueError(
                    f"Mesh_{mesh_id:03d}: format UV memiliki stride {stride} yang tidak valid."
                )
            vertex_start_offset = (
                int(info["vertex_buffer_offset"])
                + int(mesh["stream_offset"])
                + vertex_start * stride
            )
            uvs = []
            for vertex_index in range(vertex_count):
                u, v = struct.unpack_from(
                    "<2e",
                    data,
                    vertex_start_offset + vertex_index * stride + uv_offset,
                )
                if not math.isfinite(u) or not math.isfinite(v):
                    raise ValueError(f"Mesh_{mesh_id:03d}: UV tidak valid.")
                uvs.append([float(u), 1.0 - float(v)])
        output.append({
            "name": f"Mesh_{mesh_id:03d}",
            "positions": positions[f"Mesh_{mesh_id:03d}"],
            "triangles": triangles,
            "material": int(mesh["material"]),
            "draw_mode": int(mesh["draw_mode"]),
            "normals": normals,
            "uvs": uvs,
        })
    return output


def remap_mod_uvs_to_atlas(
    data: bytes,
    material_transforms: dict[int, tuple[float, float, float, float]],
) -> bytes:
    """Remap each MOD material's UVs and tangents into its atlas region."""
    if not material_transforms:
        return data
    info = parse_mod(data)
    preview_meshes = {
        str(mesh["name"]): mesh for mesh in decode_mod_preview(data)
    }
    vertex_buffer_offset = int(info["vertex_buffer_offset"])
    output = bytearray(data)
    written: dict[int, tuple[float, float]] = {}

    for mesh in info["mesh_table"]:
        material_index = int(mesh["material"])
        transform = material_transforms.get(material_index)
        if transform is None or int(mesh["index_count"]) == 0:
            continue
        if len(transform) != 4 or not all(math.isfinite(value) for value in transform):
            raise ValueError(f"Transform atlas untuk material {material_index} tidak valid.")
        u_offset, v_offset, u_scale, v_scale = transform
        if (
            u_offset < 0
            or v_offset < 0
            or u_scale <= 0
            or v_scale <= 0
            or u_offset + u_scale > 1.000001
            or v_offset + v_scale > 1.000001
        ):
            raise ValueError(f"Region atlas untuk material {material_index} di luar rentang.")

        mesh_id = int(mesh["id"])
        preview = preview_meshes.get(f"Mesh_{mesh_id:03d}")
        if preview is None:
            raise ValueError(f"Mesh_{mesh_id:03d} tidak dapat dibaca untuk remap UV.")
        positions = np.asarray(preview["positions"], dtype=np.float64)
        triangles = preview["triangles"]
        stride = int(mesh["stride"])
        format_id = int(mesh["format"])
        if format_id not in (0xD877801B, 0xA8FAB018) or stride not in (20, 32):
            raise ValueError(
                f"Mesh_{mesh_id:03d}: format vertex belum mendukung remap atlas."
            )
        start = (
            vertex_buffer_offset
            + int(mesh["stream_offset"])
            + int(mesh["vertex_start"]) * stride
        )
        uvs = []
        normals = []
        byte_offsets = []
        for vertex_index in range(int(mesh["vertex_count"])):
            byte_offset = start + vertex_index * stride
            u, v = struct.unpack_from("<2e", data, byte_offset + 16)
            if not math.isfinite(u) or not math.isfinite(v):
                raise ValueError(f"Mesh_{mesh_id:03d}: UV tidak valid.")
            if u < -1e-4 or v < -1e-4 or u > 1.0001 or v > 1.0001:
                raise ValueError(
                    f"Mesh_{mesh_id:03d}: UV di luar 0-1; atlas tidak dapat "
                    "mempertahankan tekstur wrap secara aman."
                )
            uvs.append((
                u_offset + min(1.0, max(0.0, u)) * u_scale,
                v_offset + min(1.0, max(0.0, v)) * v_scale,
            ))
            normal_values = np.asarray(
                struct.unpack_from("<3b", data, byte_offset + 8),
                dtype=np.float64,
            ) / 127.0
            normal_length = float(np.linalg.norm(normal_values))
            if normal_length <= 1e-12 or not math.isfinite(normal_length):
                raise ValueError(f"Mesh_{mesh_id:03d}: normal vertex tidak valid.")
            normals.append(normal_values / normal_length)
            byte_offsets.append(byte_offset)

        uv_array = np.asarray(uvs, dtype=np.float64)
        tangent_array = _pack_weapon_tangents(
            positions,
            np.asarray(normals, dtype=np.float64),
            uv_array,
            triangles,
        )
        tangent_bytes = np.clip(
            np.rint(tangent_array * 127.0),
            -127,
            127,
        ).astype(np.int8)
        for byte_offset, uv, tangent in zip(byte_offsets, uv_array, tangent_bytes):
            current = (float(uv[0]), float(uv[1]))
            previous = written.get(byte_offset)
            if previous is not None and previous != current:
                raise ValueError("Vertex MOD dipakai material berbeda dengan atlas berbeda.")
            written[byte_offset] = current
            struct.pack_into("<2e", output, byte_offset + 16, *current)
            output[byte_offset + 12:byte_offset + 16] = tangent.tobytes()

    remapped = bytes(output)
    updated = parse_mod(remapped)
    if (
        updated["meshes"] != info["meshes"]
        or updated["vertices"] != info["vertices"]
        or updated["indices"] != info["indices"]
    ):
        raise ValueError("Validasi struktur MOD setelah remap atlas gagal.")
    return remapped


def export_mod_preview_json(
    source: Path,
    destination: Path,
    force: bool = False,
) -> int:
    data = source.read_bytes()
    meshes = decode_mod_preview(data)
    if not meshes:
        raise ValueError("MOD tidak memiliki geometri yang dapat ditampilkan.")
    payload = {
        "schema_version": 1,
        "coordinate_space": "target_blender_rest",
        "template": str(source.resolve()),
        "meshes": meshes,
    }
    encoded = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
    _atomic_write(destination, encoded, force=force)
    return len(meshes)


def patch_mod_positions(source: Path, positions_json: Path, destination: Path, force: bool = False) -> None:
    data = bytearray(source.read_bytes())
    info = parse_mod(data)
    scales, offsets = _position_transform(data, info)
    payload = json.loads(positions_json.read_text(encoding="utf-8"))
    if payload.get("schema_version") != 1 or payload.get("coordinate_space") != "blender_local_x90":
        raise ValueError("JSON bukan hasil export_blender_vertices.py schema v1.")
    mesh_positions = payload.get("meshes")
    if not isinstance(mesh_positions, dict):
        raise ValueError("JSON tidak memiliki objek meshes.")
    expected_names = {f"Mesh_{int(mesh['id']):03d}" for mesh in info["mesh_table"]}
    if set(mesh_positions) != expected_names:
        raise ValueError(
            "Daftar objek Mesh_NNN berbeda dari MOD; jangan menghapus atau menambah objek mesh."
        )

    vb_off = int(info["vertex_buffer_offset"])
    written_positions: dict[int, tuple[int, int, int]] = {}
    for mesh in info["mesh_table"]:
        mesh_id = int(mesh["id"])
        name = f"Mesh_{mesh_id:03d}"
        positions = mesh_positions[name]
        count = int(mesh["vertex_count"])
        if not isinstance(positions, list) or len(positions) != count:
            raise ValueError(f"{name}: jumlah vertex harus tetap {count}.")
        stride = int(mesh["stride"])
        format_id = int(mesh["format"])
        if MOD_VERTEX_FORMATS.get(format_id) != stride:
            raise ValueError(f"{name}: format 0x{format_id:08x}/stride {stride} belum didukung.")
        start = vb_off + int(mesh["stream_offset"]) + int(mesh["vertex_start"]) * stride
        for vertex_index, point in enumerate(positions):
            if not isinstance(point, list) or len(point) != 3:
                raise ValueError(f"{name}[{vertex_index}] harus berupa koordinat XYZ.")
            blender_x, blender_y, blender_z = (float(value) for value in point)
            game_point = (blender_x, blender_z, -blender_y)
            quantized = tuple(
                int(round((game_point[axis] - offsets[axis]) / scales[axis]))
                for axis in range(3)
            )
            if any(value < -32768 or value > 32767 for value in quantized):
                raise ValueError(f"{name}[{vertex_index}] di luar rentang posisi MOD int16.")
            byte_offset = start + vertex_index * stride
            previous = written_positions.get(byte_offset)
            if previous is not None and previous != quantized:
                raise ValueError("Dua mesh mengubah vertex buffer yang sama secara berbeda.")
            written_positions[byte_offset] = quantized
    for byte_offset, values in written_positions.items():
        struct.pack_into("<hhh", data, byte_offset, *values)
    _atomic_write(destination, bytes(data), force=force)


def _read_weapon_source_json(path: Path) -> dict[str, object]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("schema_version") != 1:
        raise ValueError("JSON model sumber harus menggunakan schema_version 1.")
    if payload.get("coordinate_space") != "blender_world_rest":
        raise ValueError("JSON model sumber harus berada di blender_world_rest.")
    if not isinstance(payload.get("source_skeleton"), dict):
        raise ValueError("JSON model sumber tidak memiliki source_skeleton.")
    if not isinstance(payload.get("meshes"), list) or not payload["meshes"]:
        raise ValueError("JSON model sumber tidak memiliki mesh.")
    return payload


def create_bone_map_template(source_json: Path, destination: Path, force: bool = False) -> None:
    payload = _read_weapon_source_json(source_json)
    source_bones = payload["source_skeleton"].get("bones")
    if not isinstance(source_bones, list) or not source_bones:
        raise ValueError("JSON model sumber tidak memiliki daftar tulang.")
    mapping = {
        "schema_version": 1,
        "source_json": str(source_json.resolve()),
        "target_template": str(payload["template"]),
        "mapping": [
            {
                "source_index": int(bone["index"]),
                "source_name": str(bone["name"]),
                "target_index": None,
            }
            for bone in source_bones
        ],
    }
    encoded = (json.dumps(mapping, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    _atomic_write(destination, encoded, force=force)


def _target_bone_world_matrices(bones: list[dict[str, object]]) -> list[np.ndarray]:
    count = len(bones)
    game_to_blender = np.asarray(
        [
            [1.0, 0.0, 0.0, 0.0],
            [0.0, 0.0, -1.0, 0.0],
            [0.0, 1.0, 0.0, 0.0],
            [0.0, 0.0, 0.0, 1.0],
        ],
        dtype=np.float64,
    )
    local_matrices = []
    for bone in bones:
        values = np.asarray(bone["local_matrix"], dtype=np.float64)
        if values.size != 16 or not np.isfinite(values).all():
            raise ValueError("Matriks lokal skeleton target tidak valid.")
        local_matrices.append(values.reshape((4, 4)).T)

    world_game: list[np.ndarray | None] = [None] * count
    visiting: set[int] = set()

    def resolve(index: int) -> np.ndarray:
        existing = world_game[index]
        if existing is not None:
            return existing
        if index in visiting:
            raise ValueError("Hierarki skeleton target mengandung siklus.")
        visiting.add(index)
        parent = bones[index]["parent"]
        if parent is None:
            result = local_matrices[index]
        else:
            parent_index = int(parent)
            if parent_index < 0 or parent_index >= count:
                raise ValueError(f"Parent skeleton target di luar rentang: {parent_index}.")
            result = resolve(parent_index) @ local_matrices[index]
        visiting.remove(index)
        world_game[index] = result
        return result

    return [game_to_blender @ resolve(index) for index in range(count)]


def _fit_scale_to_template(
    source_positions: np.ndarray,
    template_positions: np.ndarray,
) -> float:
    if not len(source_positions) or not len(template_positions):
        raise ValueError("Tidak cukup vertex untuk menghitung skala otomatis.")
    source_min = source_positions.min(axis=0)
    source_max = source_positions.max(axis=0)
    target_min = template_positions.min(axis=0)
    target_max = template_positions.max(axis=0)
    lower_bound = 0.0
    upper_bound = float("inf")
    epsilon = 1e-12

    for axis in range(3):
        low = float(source_min[axis])
        high = float(source_max[axis])
        target_low = float(target_min[axis])
        target_high = float(target_max[axis])
        if low < -epsilon:
            if target_low >= 0:
                raise ValueError("Model sumber tidak dapat di-fit ke template tanpa translasi.")
            upper_bound = min(upper_bound, target_low / low)
        elif low > epsilon:
            lower_bound = max(lower_bound, target_low / low)
        elif target_low > epsilon:
            raise ValueError("Pivot model sumber berada di luar bounds template.")

        if high > epsilon:
            if target_high <= 0:
                raise ValueError("Model sumber tidak dapat di-fit ke template tanpa translasi.")
            upper_bound = min(upper_bound, target_high / high)
        elif high < -epsilon:
            lower_bound = max(lower_bound, target_high / high)
        elif target_high < -epsilon:
            raise ValueError("Pivot model sumber berada di luar bounds template.")

    if not np.isfinite(upper_bound) or upper_bound <= 0 or lower_bound > upper_bound:
        raise ValueError("Bounds sumber/template tidak menghasilkan skala otomatis yang valid.")
    return float(upper_bound)


def _fit_bounds_to_template(
    source_positions: np.ndarray,
    template_positions: np.ndarray,
) -> tuple[float, np.ndarray]:
    if (
        source_positions.ndim != 2
        or source_positions.shape[1] != 3
        or template_positions.ndim != 2
        or template_positions.shape[1] != 3
        or not len(source_positions)
        or not len(template_positions)
        or not np.isfinite(source_positions).all()
        or not np.isfinite(template_positions).all()
    ):
        raise ValueError("Posisi sumber/template tidak cukup atau tidak valid untuk fit-bounds.")
    source_min = source_positions.min(axis=0)
    source_max = source_positions.max(axis=0)
    template_min = template_positions.min(axis=0)
    template_max = template_positions.max(axis=0)
    source_size = source_max - source_min
    template_size = template_max - template_min
    epsilon = 1e-12
    ratios = [
        float(template_size[axis] / source_size[axis])
        for axis in range(3)
        if source_size[axis] > epsilon
    ]
    if not ratios:
        raise ValueError("Model sumber tidak memiliki ukuran bounds untuk fit-bounds.")
    applied_scale = min(ratios)
    if not np.isfinite(applied_scale) or applied_scale <= 0:
        raise ValueError("Bounds sumber/template tidak menghasilkan skala fit-bounds yang valid.")
    source_center = (source_min + source_max) * 0.5
    template_center = (template_min + template_max) * 0.5
    translation = template_center - source_center * applied_scale
    return float(applied_scale), translation


def retarget_weapon_source_json(
    source_json: Path,
    destination: Path,
    bone_mode: str = "auto-root",
    bone_map_path: Path | None = None,
    scale_mode: str = "fit-template",
    scale_factor: float = 1.0,
    force: bool = False,
) -> tuple[int, float]:
    payload = _read_weapon_source_json(source_json)
    template_path = Path(str(payload.get("template", "")))
    if not template_path.is_file():
        raise FileNotFoundError(f"MOD template tidak ditemukan: {template_path}")
    template_data = template_path.read_bytes()
    template_info = parse_mod(template_data)
    source_bones = payload["source_skeleton"].get("bones")
    target_skeleton = payload.get("target_skeleton")
    if not isinstance(source_bones, list) or not source_bones:
        raise ValueError("JSON model sumber tidak memiliki daftar tulang.")
    if not isinstance(target_skeleton, dict) or not isinstance(target_skeleton.get("bones"), list):
        raise ValueError("JSON model sumber tidak memiliki skeleton target.")

    target_bones = template_info["bone_table"]
    stored_bones = target_skeleton["bones"]
    if len(stored_bones) != len(target_bones) or int(target_skeleton.get("bone_count", -1)) != len(target_bones):
        raise ValueError("Skeleton pada JSON tidak cocok dengan MOD template.")
    for index, (stored, current) in enumerate(zip(stored_bones, target_bones)):
        if (
            int(stored.get("id", -1)) != int(current["id"])
            or stored.get("parent") != current["parent"]
        ):
            raise ValueError(f"Skeleton template berubah sejak JSON dibuat (bone {index}).")

    source_indices = [int(bone["index"]) for bone in source_bones]
    if len(set(source_indices)) != len(source_indices):
        raise ValueError("Indeks tulang sumber duplikat.")
    target_count = len(target_bones)
    if bone_mode == "auto-root":
        roots = [
            index
            for index, bone in enumerate(target_bones)
            if bone["parent"] is None
        ]
        if len(source_bones) != 1:
            raise ValueError(
                "Auto-root hanya aman untuk skeleton sumber satu tulang; "
                "buat mapping manual untuk model dengan beberapa tulang."
            )
        if len(roots) != 1:
            raise ValueError("Skeleton target harus memiliki tepat satu root untuk auto-root.")
        bone_mapping = {source_indices[0]: roots[0]}
    elif bone_mode == "manual":
        if bone_map_path is None:
            raise ValueError("Mode manual memerlukan file mapping tulang.")
        mapping_payload = json.loads(bone_map_path.read_text(encoding="utf-8"))
        if mapping_payload.get("schema_version") != 1:
            raise ValueError("File mapping tulang harus menggunakan schema_version 1.")
        if Path(str(mapping_payload.get("source_json", ""))).resolve() != source_json.resolve():
            raise ValueError("File mapping dibuat untuk JSON sumber yang berbeda.")
        if Path(str(mapping_payload.get("target_template", ""))).resolve() != template_path.resolve():
            raise ValueError("File mapping dibuat untuk MOD template yang berbeda.")
        entries = mapping_payload.get("mapping")
        if not isinstance(entries, list):
            raise ValueError("File mapping tidak memiliki daftar mapping.")
        bone_mapping = {}
        for entry in entries:
            source_index = int(entry["source_index"])
            target_index = entry.get("target_index")
            if source_index not in source_indices or source_index in bone_mapping:
                raise ValueError(f"Indeks tulang sumber mapping tidak valid: {source_index}.")
            if isinstance(target_index, bool) or not isinstance(target_index, int):
                raise ValueError(
                    f"Tentukan target_index untuk tulang sumber {entry.get('source_name')}."
                )
            if target_index < 0 or target_index >= target_count:
                raise ValueError(f"Indeks tulang target di luar rentang: {target_index}.")
            source_bone = next(bone for bone in source_bones if int(bone["index"]) == source_index)
            if str(entry.get("source_name")) != str(source_bone["name"]):
                raise ValueError(f"Nama tulang mapping tidak cocok untuk indeks {source_index}.")
            bone_mapping[source_index] = target_index
        if set(bone_mapping) != set(source_indices):
            raise ValueError("Mapping manual harus menetapkan setiap tulang sumber tepat satu kali.")
    else:
        raise ValueError(f"Mode mapping tulang tidak dikenal: {bone_mode}.")

    target_bind_matrices = _target_bone_world_matrices(target_bones)
    transforms = {}
    for bone in source_bones:
        source_index = int(bone["index"])
        matrix = np.asarray(bone["bind_world"], dtype=np.float64)
        if matrix.shape != (4, 4) or not np.isfinite(matrix).all():
            raise ValueError(f"Matriks bind tulang sumber {bone['name']} tidak valid.")
        try:
            inverse = np.linalg.inv(matrix)
        except np.linalg.LinAlgError as error:
            raise ValueError(f"Matriks bind tulang sumber {bone['name']} tidak dapat dibalik.") from error
        transforms[source_index] = (
            target_bind_matrices[bone_mapping[source_index]] @ inverse
        )

    output_meshes = []
    all_positions = []
    for mesh in payload["meshes"]:
        positions = np.asarray(mesh.get("positions"), dtype=np.float64)
        normals = np.asarray(mesh.get("normals"), dtype=np.float64)
        vertex_weights = mesh.get("bone_weights")
        if (
            positions.ndim != 2 or positions.shape[1] != 3
            or normals.shape != positions.shape
            or not isinstance(vertex_weights, list)
            or len(vertex_weights) != len(positions)
            or not np.isfinite(positions).all()
            or not np.isfinite(normals).all()
        ):
            raise ValueError(f"{mesh.get('name')}: posisi, normal, atau weight tidak valid.")

        mapped_positions = np.empty_like(positions)
        mapped_normals = np.empty_like(normals)
        mapped_weights = []
        for vertex_index, (point, normal, influences) in enumerate(
            zip(positions, normals, vertex_weights)
        ):
            if not isinstance(influences, list) or not influences:
                raise ValueError(f"{mesh.get('name')} vertex {vertex_index}: weight kosong.")
            point_h = np.asarray([*point, 1.0], dtype=np.float64)
            result_point = np.zeros(4, dtype=np.float64)
            result_normal = np.zeros(3, dtype=np.float64)
            target_weights: dict[int, float] = {}
            total_weight = 0.0
            for influence in influences:
                if not isinstance(influence, list) or len(influence) != 2:
                    raise ValueError(f"{mesh.get('name')} vertex {vertex_index}: weight tidak valid.")
                source_index = int(influence[0])
                weight = float(influence[1])
                if source_index not in transforms or not np.isfinite(weight) or weight < 0:
                    raise ValueError(
                        f"{mesh.get('name')} vertex {vertex_index}: influence tidak valid."
                    )
                if weight == 0:
                    continue
                transform = transforms[source_index]
                result_point += (transform @ point_h) * weight
                try:
                    normal_matrix = np.linalg.inv(transform[:3, :3]).T
                except np.linalg.LinAlgError as error:
                    raise ValueError(
                        f"{mesh.get('name')} vertex {vertex_index}: transform normal singular."
                    ) from error
                result_normal += (normal_matrix @ normal) * weight
                target_index = bone_mapping[source_index]
                target_weights[target_index] = target_weights.get(target_index, 0.0) + weight
                total_weight += weight
            if total_weight <= 0 or not np.isfinite(total_weight):
                raise ValueError(f"{mesh.get('name')} vertex {vertex_index}: total weight tidak valid.")
            if abs(result_point[3]) < 1e-12:
                raise ValueError(f"{mesh.get('name')} vertex {vertex_index}: koordinat homogen invalid.")
            result_point = result_point[:3] / result_point[3]
            normal_length = float(np.linalg.norm(result_normal))
            if normal_length <= 1e-12 or not np.isfinite(normal_length):
                raise ValueError(f"{mesh.get('name')} vertex {vertex_index}: normal hasil retarget invalid.")
            mapped_positions[vertex_index] = result_point
            mapped_normals[vertex_index] = result_normal / normal_length
            mapped_weights.append([
                [target_index, weight / total_weight]
                for target_index, weight in sorted(
                    target_weights.items(), key=lambda item: (-item[1], item[0])
                )
            ])

        triangles = mesh.get("triangles")
        if not isinstance(triangles, list):
            raise ValueError(f"{mesh.get('name')}: topology triangle tidak valid.")
        for triangle in triangles:
            if (
                not isinstance(triangle, list)
                or len(triangle) != 3
                or any(
                    isinstance(index, bool)
                    or not isinstance(index, int)
                    or index < 0
                    or index >= len(mapped_positions)
                    for index in triangle
                )
            ):
                raise ValueError(f"{mesh.get('name')}: indeks triangle di luar rentang.")
        output_mesh = dict(mesh)
        output_mesh["positions"] = mapped_positions.tolist()
        output_mesh["normals"] = mapped_normals.tolist()
        output_mesh["bone_weights"] = mapped_weights
        output_meshes.append(output_mesh)
        all_positions.append(mapped_positions)

    joined_positions = np.concatenate(all_positions, axis=0)
    applied_translation = np.zeros(3, dtype=np.float64)
    if scale_mode == "fit-template":
        target_position_sets = decode_mod_positions(template_data)
        template_positions = np.asarray(
            [point for mesh_points in target_position_sets.values() for point in mesh_points],
            dtype=np.float64,
        )
        applied_scale = _fit_scale_to_template(joined_positions, template_positions)
    elif scale_mode == "fit-bounds":
        target_position_sets = decode_mod_positions(template_data)
        template_positions = np.asarray(
            [point for mesh_points in target_position_sets.values() for point in mesh_points],
            dtype=np.float64,
        )
        applied_scale, applied_translation = _fit_bounds_to_template(
            joined_positions,
            template_positions,
        )
    elif scale_mode == "factor":
        applied_scale = float(scale_factor)
        if not np.isfinite(applied_scale) or applied_scale <= 0:
            raise ValueError("Faktor skala harus finite dan lebih besar dari 0.")
    else:
        raise ValueError(f"Mode skala tidak dikenal: {scale_mode}.")

    for mesh in output_meshes:
        mesh["positions"] = (
            np.asarray(mesh["positions"], dtype=np.float64) * applied_scale
            + applied_translation
        ).tolist()
    result = dict(payload)
    result["source_coordinate_space"] = payload["coordinate_space"]
    result["coordinate_space"] = "target_blender_rest"
    result["target_skeleton"] = {
        "bone_count": len(target_bones),
        "bones": [
            {
                "index": index,
                "id": int(bone["id"]),
                "parent": bone["parent"],
                "local_matrix": list(bone["local_matrix"]),
                "absolute_matrix": list(bone["absolute_matrix"]),
            }
            for index, bone in enumerate(target_bones)
        ],
    }
    result["meshes"] = output_meshes
    result["retargeting"] = {
        "status": "ready_for_mod_writer",
        "bone_mode": bone_mode,
        "mapping": [
            {
                "source_index": source_index,
                "source_name": next(
                    str(bone["name"])
                    for bone in source_bones
                    if int(bone["index"]) == source_index
                ),
                "target_index": target_index,
            }
            for source_index, target_index in sorted(bone_mapping.items())
        ],
        "scale_mode": scale_mode,
        "scale_factor": applied_scale,
        "scale_translation": applied_translation.tolist(),
        "scale_pivot": (
            "target_bounds_center" if scale_mode == "fit-bounds"
            else "target_model_origin"
        ),
    }
    encoded = (json.dumps(result, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    _atomic_write(destination, encoded, force=force)
    return len(source_bones), applied_scale


def _to_game_uvs(uv_values: np.ndarray, flip_v: bool = True) -> np.ndarray:
    """UV Blender (V dari bawah) -> UV MOD (V dari atas, seperti baris TEX)."""
    if not flip_v:
        return uv_values
    return np.column_stack([uv_values[:, 0], 1.0 - uv_values[:, 1]])


def create_texture_atlas(
    images: dict[str, str | Path | None],
    max_dimension: int = TEXTURE_ATLAS_MAX_DIMENSION,
    padding: int = TEXTURE_ATLAS_PADDING,
) -> tuple[np.ndarray, dict[str, tuple[float, float, float, float]], bool]:
    """Pack base-color images into one atlas and return per-image UV transforms."""
    if not images:
        raise ValueError("Atlas membutuhkan setidaknya satu tekstur.")
    if (
        isinstance(max_dimension, bool)
        or not isinstance(max_dimension, int)
        or not 1 <= max_dimension <= 0x1FFF
    ):
        raise ValueError("Sisi maksimum atlas harus berada di antara 1 dan 8191 px.")
    if isinstance(padding, bool) or not isinstance(padding, int) or padding < 0:
        raise ValueError("Padding atlas harus berupa integer non-negatif.")

    loaded: dict[str, np.ndarray] = {}
    for key, path in images.items():
        if not isinstance(key, str) or not key:
            raise ValueError("Key tekstur atlas tidak boleh kosong.")
        if key in loaded:
            raise ValueError(f"Key tekstur atlas duplikat: {key!r}.")
        if path is None:
            loaded[key] = np.full((MASK_FLAT_TEXTURE_SIZE, MASK_FLAT_TEXTURE_SIZE, 4), 255, dtype=np.uint8)
            continue
        image_path = Path(path)
        if not image_path.is_file():
            raise FileNotFoundError(f"Gambar atlas tidak ditemukan: {image_path}")
        with Image.open(image_path) as source:
            loaded[key] = np.asarray(source.convert("RGBA"), dtype=np.uint8)

    count = len(loaded)
    maximum_width = max(int(image.shape[1]) for image in loaded.values())
    maximum_height = max(int(image.shape[0]) for image in loaded.values())
    cell_width = maximum_width + padding * 2
    cell_height = maximum_height + padding * 2
    columns = min(
        count,
        max(1, math.ceil(math.sqrt(count * cell_height / cell_width))),
    )
    rows = math.ceil(count / columns)
    width = columns * cell_width
    height = rows * cell_height
    canvas = np.full((height, width, 4), 255, dtype=np.uint8)

    placements: dict[str, tuple[int, int, int, int]] = {}
    for index, key in enumerate(sorted(loaded, key=str.casefold)):
        image = loaded[key]
        image_height, image_width = image.shape[:2]
        cell_x = (index % columns) * cell_width
        cell_y = (index // columns) * cell_height
        content_x = cell_x + padding
        content_y = cell_y + padding
        padded = np.pad(
            image,
            ((padding, padding), (padding, padding), (0, 0)),
            mode="edge",
        )
        canvas[
            cell_y:cell_y + image_height + padding * 2,
            cell_x:cell_x + image_width + padding * 2,
        ] = padded
        placements[key] = (content_x, content_y, image_width, image_height)

    resized = max(width, height) > max_dimension
    if resized:
        scale = max_dimension / max(width, height)
        resized_width = max(1, int(round(width * scale)))
        resized_height = max(1, int(round(height * scale)))
        canvas = np.asarray(
            Image.fromarray(canvas).resize(
                (resized_width, resized_height),
                Image.Resampling.LANCZOS,
            ),
            dtype=np.uint8,
        )
        scale_x = resized_width / width
        scale_y = resized_height / height
    else:
        resized_width, resized_height = width, height
        scale_x = scale_y = 1.0

    transforms = {}
    for key, (x, y, image_width, image_height) in placements.items():
        left = int(round(x * scale_x))
        top = int(round(y * scale_y))
        right = max(left + 1, int(round((x + image_width) * scale_x)))
        bottom = max(top + 1, int(round((y + image_height) * scale_y)))
        transforms[key] = (
            left / resized_width,
            top / resized_height,
            (right - left) / resized_width,
            (bottom - top) / resized_height,
        )
    return canvas, transforms, resized


def _pack_weapon_tangents(
    positions: np.ndarray,
    normals: np.ndarray,
    uvs: np.ndarray,
    triangles: list[list[int]],
) -> np.ndarray:
    tangent_sum = np.zeros_like(positions)
    bitangent_sum = np.zeros_like(positions)
    for triangle in triangles:
        indices = np.asarray(triangle, dtype=np.int64)
        p0, p1, p2 = positions[indices]
        uv0, uv1, uv2 = uvs[indices]
        edge1 = p1 - p0
        edge2 = p2 - p0
        delta1 = uv1 - uv0
        delta2 = uv2 - uv0
        determinant = float(delta1[0] * delta2[1] - delta1[1] * delta2[0])
        if abs(determinant) <= 1e-12:
            continue
        reciprocal = 1.0 / determinant
        tangent = (edge1 * delta2[1] - edge2 * delta1[1]) * reciprocal
        bitangent = (edge2 * delta1[0] - edge1 * delta2[0]) * reciprocal
        tangent_sum[indices] += tangent
        bitangent_sum[indices] += bitangent

    output = np.empty((len(positions), 4), dtype=np.float64)
    for index, normal in enumerate(normals):
        tangent = tangent_sum[index] - normal * float(np.dot(normal, tangent_sum[index]))
        length = float(np.linalg.norm(tangent))
        if length <= 1e-12:
            axis = np.zeros(3, dtype=np.float64)
            axis[int(np.argmin(np.abs(normal)))] = 1.0
            tangent = np.cross(normal, axis)
            length = float(np.linalg.norm(tangent))
        if length <= 1e-12 or not np.isfinite(length):
            raise ValueError(f"Tangent vertex {index} tidak dapat dihitung.")
        tangent /= length
        handedness = -1.0 if float(np.dot(np.cross(normal, tangent), bitangent_sum[index])) < 0 else 1.0
        output[index] = (*tangent, handedness)
    return output


def _build_weapon_envelope(bone_id: int, game_positions: np.ndarray) -> bytes:
    if not len(game_positions) or not np.isfinite(game_positions).all():
        raise ValueError("Vertex envelope kosong atau mengandung koordinat tidak valid.")
    minimum = game_positions.min(axis=0)
    maximum = game_positions.max(axis=0)
    center = (minimum + maximum) / 2.0
    half_extents = (maximum - minimum) / 2.0
    radius = float(np.linalg.norm(game_positions - center, axis=1).max())
    obb = (
        1.0, 0.0, 0.0, 0.0,
        0.0, 1.0, 0.0, 0.0,
        0.0, 0.0, 1.0, 0.0,
        float(center[0]), float(center[1]), float(center[2]), 1.0,
    )
    return struct.pack(
        "<I12x4f4f4f16f4f",
        bone_id,
        float(center[0]), float(center[1]), float(center[2]), radius,
        float(minimum[0]), float(minimum[1]), float(minimum[2]), 0.0,
        float(maximum[0]), float(maximum[1]), float(maximum[2]), 0.0,
        *obb,
        float(half_extents[0]), float(half_extents[1]), float(half_extents[2]), 0.0,
    )


def _image_has_translucency(path: Path) -> bool:
    """True bila gambar punya piksel dengan alpha < 255."""
    with Image.open(path) as image:
        alpha = image.convert("RGBA").getchannel("A")
    return alpha.getextrema()[0] < 255


def _find_mask_image(base_color: Path) -> Path | None:
    """Cari gambar mask di folder yang sama dengan nama ``<base>_s.<ext>``."""
    wanted = {
        f"{base_color.stem}_s{suffix}".casefold() for suffix in MRL_MASK_IMAGE_SUFFIXES
    }
    try:
        siblings = sorted(base_color.parent.iterdir())
    except OSError:
        return None
    for sibling in siblings:
        if sibling.name.casefold() in wanted and sibling.is_file():
            return sibling
    return None


def _template_texture_path(
    work_root: Path,
    texture_paths: list[str],
    slot: object,
) -> Path | None:
    """Path file TEX di folder ekstrak ARC untuk slot MRL 1-based, atau None."""
    if isinstance(slot, bool) or not isinstance(slot, int) or not 1 <= slot <= len(texture_paths):
        return None
    return work_root / _safe_relative_path(
        str(texture_paths[slot - 1]).replace("\\", "/")
    ).with_suffix(".tex")


def _template_mask_level(path: Path) -> int:
    """Rata-rata channel pertama TEX mask template (0-255); 128 bila tidak terbaca."""
    try:
        image = decode_tex_mip(parse_tex(path.read_bytes()), 0)
        return int(np.clip(np.rint(image[..., 0].astype(np.float64).mean()), 0, 255))
    except (OSError, ValueError, KeyError, IndexError):
        return 128


_CLASS_PREFERENCE = {
    # Sumber opaque HARUS memakai material opaque; kelas lain hanya sebagai jalan terakhir.
    "opaque": ("opaque",),
    "alpha": ("alpha", "blend"),
    "blend": ("blend", "alpha"),
}


def mod_material_uses_a_map(name: bytes) -> bool:
    """Nama shader ``XfBA_*`` memakai peta A (slot BM+A); ``XfB__*`` tidak."""
    return name[3:4] == b"A"


def _select_template_materials(
    materials: list[dict[str, object]],
    states: list[dict[str, object]],
    first_target_material: int,
    material_classes: dict[str, str],
    notes: list[dict[str, object]],
    warnings: list[str],
    reserved_targets: set[int] | None = None,
) -> list[int]:
    """Pilih slot material template untuk tiap material sumber berdasarkan kelas render.

    Kelas sumber: ``opaque`` (default), ``alpha`` (gambar punya piksel transparan) atau
    ``blend`` (hanya bila dipilih pengguna). Sumber opaque hanya boleh memakai material
    template opaque, karena material alpha/blend digambar di pass transparan (tanpa
    bayangan, pencahayaan berbeda) dan bisa tampak putih polos. Bila kelas yang cocok
    habis, slot bebas lain dipakai dan sebuah peringatan dicatat.
    """
    count = len(states)
    reserved_targets = set(reserved_targets or ())
    if any(not 0 <= target < count for target in reserved_targets):
        raise ValueError("Slot material yang dicadangkan berada di luar rentang.")
    order = sorted(range(count), key=lambda index: (index - first_target_material) % count)
    used: set[int] = set()
    targets: list[int] = []
    for material in materials:
        name = str(material["name"])
        requested = material_classes.get(name)
        if requested is not None:
            reason = "dipilih pengguna"
        else:
            texture = material.get("texture_path")
            translucent = bool(texture) and _image_has_translucency(Path(str(texture)))
            requested = "alpha" if translucent else "opaque"
            reason = "gambar punya alpha" if translucent else "gambar tanpa alpha"
        pick = None
        for wanted in _CLASS_PREFERENCE[requested]:
            pick = next(
                (
                    index for index in order
                    if index not in used
                    and index not in reserved_targets
                    and states[index]["render_class"] == wanted
                ),
                None,
            )
            if pick is not None:
                break
        fallback = pick is None
        if pick is None:
            pick = next(
                (
                    index for index in order
                    if index not in used and index not in reserved_targets
                ),
                None,
            )
            if pick is None:
                raise ValueError(
                    "Jumlah material sumber melebihi slot material pada MOD/MRL template."
                )
            warnings.append(
                f"Material {name!r} butuh kelas {requested} tetapi template tidak punya "
                f"slot {requested} yang tersisa; memakai material {pick} "
                f"({states[pick]['render_class']})."
            )
        used.add(pick)
        targets.append(pick)
        notes.append({
            "name": name,
            "class": requested,
            "class_reason": reason,
            "target_class": str(states[pick]["render_class"]),
            "class_fallback": fallback,
        })
    return targets


def _source_material_texture_plan(
    source_meshes: list[dict[str, object]],
    first_target_material: int,
    target_selector: Callable[[list[dict[str, object]]], list[int]] | None = None,
) -> tuple[list[dict[str, object]], list[list[int]]]:
    materials: list[dict[str, object]] = []
    material_indices: dict[tuple[str, str], int] = {}
    mesh_slots: list[list[int | None]] = []
    for mesh_index, mesh in enumerate(source_meshes):
        names = mesh.get("materials")
        textures = mesh.get("material_textures")
        if not isinstance(names, list) or not names:
            raise ValueError(
                f"{mesh.get('name')}: source JSON tidak memiliki slot material; "
                "ekspor ulang model dengan versi terbaru."
            )
        if not isinstance(textures, list) or len(textures) != len(names):
            raise ValueError(
                f"{mesh.get('name')}: tekstur base-color per material tidak tersedia; "
                "ekspor ulang model dengan versi terbaru."
            )
        triangle_materials = mesh.get("triangle_materials")
        if triangle_materials is None:
            used_slots = set(range(len(names)))
        elif isinstance(triangle_materials, list):
            used_slots = set()
            for source_material in triangle_materials:
                if (
                    isinstance(source_material, bool)
                    or not isinstance(source_material, int)
                    or source_material < 0
                    or source_material >= len(names)
                ):
                    raise ValueError(
                        f"{mesh.get('name')}: triangle merujuk slot material di luar rentang."
                    )
                used_slots.add(source_material)
        else:
            raise ValueError(
                f"{mesh.get('name')}: material index per triangle tidak valid."
            )
        local_slots = []
        for slot_index, (name_value, texture_value) in enumerate(zip(names, textures)):
            if slot_index not in used_slots:
                local_slots.append(None)
                continue
            name = str(name_value) if name_value else f"Mesh_{mesh_index:03d}_Material_{slot_index:03d}"
            texture_path = str(texture_value) if texture_value else ""
            identity = (name, str(Path(texture_path).resolve()).casefold() if texture_path else "")
            unique_index = material_indices.get(identity)
            if unique_index is None:
                unique_index = len(materials)
                material_indices[identity] = unique_index
                materials.append({
                    "name": name,
                    "texture_path": texture_path or None,
                })
            local_slots.append(unique_index)
        mesh_slots.append(local_slots)

    if target_selector is None:
        targets = [first_target_material + index for index in range(len(materials))]
    else:
        targets = target_selector(materials)
        if (
            len(targets) != len(materials)
            or len(set(targets)) != len(targets)
            or any(isinstance(target, bool) or not isinstance(target, int) for target in targets)
        ):
            raise ValueError("Pemilihan material template menghasilkan target yang tidak valid.")
    for material, target in zip(materials, targets):
        material["target_index"] = target
    mesh_assignments = [
        [targets[slot] if slot is not None else first_target_material for slot in slots]
        for slots in mesh_slots
    ]
    return materials, mesh_assignments


def _normalize_charge_aura_surface_offset(value: object, mesh_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{mesh_name}: offset aura harus berupa angka.")
    offset = float(value)
    if not math.isfinite(offset):
        raise ValueError(f"{mesh_name}: offset aura harus berupa angka hingga.")
    steps = round(
        (offset - CHARGE_AURA_SURFACE_OFFSET_MIN)
        / CHARGE_AURA_SURFACE_OFFSET_STEP
    )
    normalized = (
        CHARGE_AURA_SURFACE_OFFSET_MIN
        + steps * CHARGE_AURA_SURFACE_OFFSET_STEP
    )
    if (
        offset < CHARGE_AURA_SURFACE_OFFSET_MIN - 1e-8
        or offset > CHARGE_AURA_SURFACE_OFFSET_MAX + 1e-8
        or abs(offset - normalized) > 1e-8
    ):
        raise ValueError(
            f"{mesh_name}: offset aura harus antara "
            f"{CHARGE_AURA_SURFACE_OFFSET_MIN:g} dan "
            f"{CHARGE_AURA_SURFACE_OFFSET_MAX:g} dengan kelipatan "
            f"{CHARGE_AURA_SURFACE_OFFSET_STEP:g}."
        )
    return round(normalized, 2)


def _make_charge_aura_meshes(
    source_meshes: list[dict[str, object]],
    selected_mesh_names: list[str],
    mesh_offsets: dict[str, float] | None = None,
) -> list[dict[str, object]]:
    if mesh_offsets is None:
        mesh_offsets = {}
    if not isinstance(mesh_offsets, dict):
        raise ValueError("Offset mesh charge aura harus berupa object.")
    selected_names = set(selected_mesh_names)
    if any(not isinstance(name, str) or not name for name in mesh_offsets):
        raise ValueError("Nama mesh untuk offset aura harus berupa teks.")
    unselected_offsets = set(mesh_offsets) - selected_names
    if unselected_offsets:
        raise ValueError(
            "Offset aura hanya boleh ditentukan untuk mesh terpilih: "
            + ", ".join(sorted(unselected_offsets))
        )
    normalized_offsets = {
        name: _normalize_charge_aura_surface_offset(value, name)
        for name, value in mesh_offsets.items()
    }

    by_name: dict[str, dict[str, object]] = {}
    for mesh in source_meshes:
        name = mesh.get("name")
        if not isinstance(name, str) or not name:
            raise ValueError("Setiap mesh sumber harus memiliki nama sebelum memilih aura.")
        if name in by_name:
            raise ValueError(f"Nama mesh sumber tidak unik: {name!r}.")
        by_name[name] = mesh

    missing = sorted(set(selected_mesh_names) - by_name.keys())
    if missing:
        raise ValueError(
            "Mesh aura tidak ditemukan dalam JSON retarget: " + ", ".join(missing)
        )

    aura_meshes = []
    generated_names = set(by_name)
    for mesh_name in selected_mesh_names:
        source = by_name[mesh_name]
        aura_name = f"{mesh_name}__charge_aura"
        if aura_name in generated_names:
            raise ValueError(f"Nama mesh overlay sudah digunakan: {aura_name!r}.")
        generated_names.add(aura_name)

        materials = source.get("materials")
        textures = source.get("material_textures")
        triangles = source.get("triangles")
        triangle_materials = source.get("triangle_materials")
        positions = np.asarray(source.get("positions"), dtype=np.float64)
        normals = np.asarray(source.get("normals"), dtype=np.float64)
        uvs = source.get("uv")
        weights = source.get("bone_weights")
        if (
            not isinstance(materials, list)
            or not materials
            or not isinstance(textures, list)
            or len(textures) != len(materials)
            or not isinstance(triangles, list)
            or not triangles
            or positions.ndim != 2
            or positions.shape[1] != 3
            or normals.shape != positions.shape
            or not isinstance(uvs, list)
            or len(uvs) != len(positions)
            or not isinstance(weights, list)
            or len(weights) != len(positions)
            or not np.isfinite(positions).all()
            or not np.isfinite(normals).all()
        ):
            raise ValueError(
                f"{mesh_name}: geometri/tekstur tidak cukup untuk membuat overlay aura."
            )

        if triangle_materials is None:
            used_slots = {0}
        elif (
            isinstance(triangle_materials, list)
            and len(triangle_materials) == len(triangles)
        ):
            used_slots = set()
            for slot in triangle_materials:
                if (
                    isinstance(slot, bool)
                    or not isinstance(slot, int)
                    or not 0 <= slot < len(materials)
                ):
                    raise ValueError(
                        f"{mesh_name}: indeks material triangle tidak valid."
                    )
                used_slots.add(slot)
        else:
            raise ValueError(f"{mesh_name}: daftar material per triangle tidak valid.")

        image_paths = {
            str(textures[slot])
            for slot in used_slots
            if textures[slot]
        }
        resolved_images = {
            str(Path(image).resolve()).casefold()
            for image in image_paths
        }
        if len(resolved_images) != 1:
            raise ValueError(
                f"{mesh_name}: overlay aura memerlukan satu Base Color image yang "
                "dipakai oleh seluruh permukaan mesh terpilih."
            )
        image_path = next(iter(image_paths))
        if not Path(image_path).is_file():
            raise FileNotFoundError(
                f"{mesh_name}: gambar Base Color untuk aura tidak ditemukan: {image_path}"
            )

        normal_lengths = np.linalg.norm(normals, axis=1)
        if np.any(normal_lengths <= 1e-12):
            raise ValueError(
                f"{mesh_name}: normal nol tidak dapat dipakai untuk overlay aura."
            )
        expanded_positions = (
            positions
            + normals / normal_lengths[:, np.newaxis]
            * normalized_offsets.get(mesh_name, CHARGE_AURA_SURFACE_OFFSET)
        )
        aura_meshes.append({
            "name": aura_name,
            "positions": expanded_positions.tolist(),
            "normals": copy.deepcopy(source["normals"]),
            "uv": copy.deepcopy(uvs),
            "bone_weights": copy.deepcopy(weights),
            "triangles": copy.deepcopy(triangles),
            "triangle_materials": [0] * len(triangles),
            "materials": [CHARGE_AURA_SOURCE_MATERIAL],
            "material_textures": [image_path],
            "_weaponmod_charge_aura": True,
        })
    return aura_meshes


def _charge_aura_template_vertex_attributes(
    template_data: bytes,
    template_info: dict[str, object],
    mesh: dict[str, object],
) -> tuple[int, bytes]:
    if (
        int(mesh["format"]) != 0xCBF6C01A
        or int(mesh["stride"]) != 24
        or int(mesh["weights"]) != 1
    ):
        raise ValueError(
            "Format vertex mesh aura template belum didukung; dibutuhkan "
            "format CBF6C01A dengan stride 24 dan satu influence."
        )

    vertex_count = int(mesh["vertex_count"])
    if vertex_count <= 0:
        raise ValueError("Mesh aura template tidak memiliki vertex.")
    start = (
        int(template_info["vertex_buffer_offset"])
        + int(mesh["stream_offset"])
        + int(mesh["vertex_start"]) * 24
    )
    if start < 0 or start + vertex_count * 24 > len(template_data):
        raise ValueError("Data vertex mesh aura template berada di luar MOD.")

    attributes = {
        (
            template_data[start + vertex * 24 + 11],
            template_data[start + vertex * 24 + 20:start + vertex * 24 + 24],
        )
        for vertex in range(vertex_count)
    }
    if len(attributes) != 1:
        raise ValueError(
            "Mesh aura template harus memakai nilai occlusion dan warna vertex "
            "yang seragam agar dapat dipindahkan ke geometri baru."
        )
    return next(iter(attributes))


def _split_source_mesh_by_material(
    mesh: dict[str, object],
    target_materials: list[int],
    mesh_index: int,
) -> list[tuple[dict[str, object], int]]:
    triangles = mesh.get("triangles")
    triangle_materials = mesh.get("triangle_materials")
    material_names = mesh.get("materials")
    if (
        not isinstance(triangles, list)
        or not isinstance(triangle_materials, list)
        or len(triangle_materials) != len(triangles)
        or not isinstance(material_names, list)
        or len(target_materials) != len(material_names)
    ):
        raise ValueError(f"{mesh.get('name')}: material index per triangle tidak valid.")

    positions = mesh.get("positions")
    normals = mesh.get("normals")
    uv_values = mesh.get("uv")
    weights = mesh.get("bone_weights")
    if not (
        isinstance(positions, list)
        and isinstance(normals, list)
        and isinstance(uv_values, list)
        and isinstance(weights, list)
    ):
        raise ValueError(f"{mesh.get('name')}: data vertex untuk split material tidak valid.")
    vertex_positions = positions
    vertex_normals = normals
    vertex_uvs = uv_values
    vertex_weights = weights

    grouped: dict[int, list[list[int]]] = {}
    for triangle, source_material in zip(triangles, triangle_materials):
        if (
            isinstance(source_material, bool)
            or not isinstance(source_material, int)
            or source_material < 0
            or source_material >= len(target_materials)
        ):
            raise ValueError(
                f"{mesh.get('name')}: triangle merujuk slot material di luar rentang."
            )
        if (
            not isinstance(triangle, list)
            or len(triangle) != 3
            or any(
                isinstance(index, bool)
                or not isinstance(index, int)
                or index < 0
                or index >= len(positions)
                for index in triangle
            )
        ):
            raise ValueError(f"{mesh.get('name')}: indeks triangle di luar rentang.")
        target_index = target_materials[source_material]
        grouped.setdefault(target_index, []).append(triangle)

    result = []
    for target_index, material_triangles in grouped.items():
        part = dict(mesh)
        part["name"] = f"{mesh.get('name', f'Mesh_{mesh_index:03d}')}_material_{target_index}"
        part_positions = []
        part_normals = []
        part_uvs = []
        part_weights = []
        part_triangles = []
        for triangle in material_triangles:
            face = []
            for vertex_index in triangle:
                face.append(len(part_positions))
                part_positions.append(vertex_positions[vertex_index])
                part_normals.append(vertex_normals[vertex_index])
                part_uvs.append(vertex_uvs[vertex_index])
                part_weights.append(vertex_weights[vertex_index])
            part_triangles.append(face)
        part["positions"] = part_positions
        part["normals"] = part_normals
        part["uv"] = part_uvs
        part["bone_weights"] = part_weights
        part["triangles"] = part_triangles
        result.append((part, target_index))
    return result


def _split_source_mesh_by_vertex_limit(
    mesh: dict[str, object],
    vertex_limit: int = MOD_MAX_MESH_VERTICES,
) -> list[dict[str, object]]:
    positions = mesh.get("positions")
    if not isinstance(positions, list) or len(positions) <= vertex_limit:
        return [mesh]
    if vertex_limit < 3:
        raise ValueError("Batas vertex per mesh harus cukup untuk satu triangle.")

    name = str(mesh.get("name", "Mesh"))
    normals = mesh.get("normals")
    uv_values = mesh.get("uv")
    weights = mesh.get("bone_weights")
    triangles = mesh.get("triangles")
    if not (
        isinstance(normals, list)
        and len(normals) == len(positions)
        and isinstance(uv_values, list)
        and len(uv_values) == len(positions)
        and isinstance(weights, list)
        and len(weights) == len(positions)
        and isinstance(triangles, list)
        and triangles
    ):
        raise ValueError(f"{name}: posisi, normal, UV, weight, atau triangle tidak valid.")

    chunks: list[dict[str, object]] = []
    vertex_map: dict[int, int] = {}
    chunk_positions = []
    chunk_normals = []
    chunk_uvs = []
    chunk_weights = []
    chunk_triangles = []

    def finish_chunk() -> None:
        if not chunk_triangles:
            return
        chunk = dict(mesh)
        chunk["positions"] = list(chunk_positions)
        chunk["normals"] = list(chunk_normals)
        chunk["uv"] = list(chunk_uvs)
        chunk["bone_weights"] = list(chunk_weights)
        chunk["triangles"] = list(chunk_triangles)
        chunks.append(chunk)

    for triangle in triangles:
        if (
            not isinstance(triangle, list)
            or len(triangle) != 3
            or any(
                isinstance(index, bool)
                or not isinstance(index, int)
                or index < 0
                or index >= len(positions)
                for index in triangle
            )
        ):
            raise ValueError(f"{name}: indeks triangle di luar rentang.")
        new_vertices = {index for index in triangle if index not in vertex_map}
        if chunk_triangles and len(vertex_map) + len(new_vertices) > vertex_limit:
            finish_chunk()
            vertex_map = {}
            chunk_positions = []
            chunk_normals = []
            chunk_uvs = []
            chunk_weights = []
            chunk_triangles = []

        remapped_triangle = []
        for source_index in triangle:
            target_index = vertex_map.get(source_index)
            if target_index is None:
                target_index = len(chunk_positions)
                vertex_map[source_index] = target_index
                chunk_positions.append(positions[source_index])
                chunk_normals.append(normals[source_index])
                chunk_uvs.append(uv_values[source_index])
                chunk_weights.append(weights[source_index])
            remapped_triangle.append(target_index)
        chunk_triangles.append(remapped_triangle)
    finish_chunk()

    base_name = name
    for index, chunk in enumerate(chunks, 1):
        if len(chunks) > 1:
            chunk["name"] = f"{base_name}_part_{index:03d}"
    return chunks


def _select_writer_basis_mesh(
    template_info: dict[str, object],
) -> tuple[dict[str, object], bool]:
    excluded_draw_modes = (0, 0x20, 0x1020, 0xE4C0)
    meshes = template_info["mesh_table"]
    compatible = [
        mesh for mesh in meshes
        if mesh["format"] in (0xD877801B, 0xA8FAB018)
        and mesh["weights"] == 1
        and mesh["draw_mode"] not in excluded_draw_modes
    ]
    use_template_format = bool(compatible)
    if not compatible:
        compatible = [
            mesh for mesh in meshes
            if mesh["vertex_count"] > 0
            and mesh["index_count"] > 0
            and mesh["draw_mode"] not in excluded_draw_modes
        ]
    if not compatible:
        raise ValueError("MOD template tidak memiliki mesh normal yang dapat dijadikan basis.")
    basis = next(
        (mesh for mesh in compatible if mesh["draw_mode"] == 0xEFFF),
        compatible[0],
    )
    return basis, use_template_format


def build_weapon_mod_from_json(
    retargeted_json: Path,
    destination: Path,
    material_index: int | None = None,
    force: bool = False,
    material_assignments: list[list[int]] | None = None,
    texture_count: int | None = None,
    flip_v: bool = True,
    charge_aura_template_mesh_id: int | None = None,
) -> tuple[int, int]:
    """Tulis MOD baru dari JSON retarget.

    UV di JSON memakai konvensi Blender (V dari bawah). File MOD memakai V dari atas
    seperti TEX, jadi ``flip_v=True`` menulis ``1 - V``. Matikan hanya untuk eksperimen.
    """
    payload = json.loads(retargeted_json.read_text(encoding="utf-8"))
    if payload.get("schema_version") != 1 or payload.get("coordinate_space") != "target_blender_rest":
        raise ValueError("Input harus JSON retargeted schema v1.")
    if payload.get("retargeting", {}).get("status") != "ready_for_mod_writer":
        raise ValueError("JSON belum melalui tahap retarget.")
    template_path = Path(str(payload.get("template", "")))
    if not template_path.is_file():
        raise FileNotFoundError(f"MOD template tidak ditemukan: {template_path}")
    template_data = template_path.read_bytes()
    template_info = parse_mod(template_data)
    charge_aura_template_mesh = None
    charge_aura_vertex_attributes = None
    if charge_aura_template_mesh_id is not None:
        charge_aura_template_mesh = next(
            (
                mesh for mesh in template_info["mesh_table"]
                if int(mesh["id"]) == charge_aura_template_mesh_id
            ),
            None,
        )
        if charge_aura_template_mesh is None:
            raise ValueError("Mesh template material aura tidak ditemukan.")
        charge_aura_vertex_attributes = _charge_aura_template_vertex_attributes(
            template_data,
            template_info,
            charge_aura_template_mesh,
        )
    source_meshes = payload.get("meshes")
    if not isinstance(source_meshes, list) or not source_meshes:
        raise ValueError("JSON retarget tidak memiliki mesh.")
    if len(source_meshes) > 0xFFFF:
        raise ValueError("Jumlah mesh melampaui batas MOD.")

    basis_mesh, use_template_vertex_format = _select_writer_basis_mesh(template_info)
    basis_record = struct.unpack_from(
        "<HHIIIIIIIIBBHHHI",
        template_data,
        int(template_info["meshes_offset"]) + int(basis_mesh["id"]) * 48,
    )
    target_material = int(basis_mesh["material"]) if material_index is None else material_index
    if target_material < 0 or target_material >= int(template_info["materials"]):
        raise ValueError(f"Indeks material target di luar rentang: {target_material}.")
    output_texture_count = (
        int(template_info["texture_count"]) if texture_count is None else texture_count
    )
    if (
        isinstance(output_texture_count, bool)
        or not isinstance(output_texture_count, int)
        or not 0 <= output_texture_count <= 0xFFFFFFFF
    ):
        raise ValueError("Jumlah TEX pada header MOD harus berada di rentang uint32.")
    if material_assignments is not None and len(material_assignments) != len(source_meshes):
        raise ValueError("Daftar material assignment tidak cocok dengan jumlah mesh sumber.")
    if len(payload.get("target_skeleton", {}).get("bones", [])) != int(template_info["bones"]):
        raise ValueError("Skeleton JSON tidak cocok dengan MOD template.")

    meshes_to_write = []
    for mesh_index, mesh in enumerate(source_meshes):
        if not isinstance(mesh, dict):
            raise ValueError(f"Mesh sumber ke-{mesh_index} tidak valid.")
        if material_assignments is None:
            parts = [(mesh, target_material)]
        else:
            parts = _split_source_mesh_by_material(
                mesh,
                material_assignments[mesh_index],
                mesh_index,
            )
        for mesh_part, target_index in parts:
            if target_index < 0 or target_index >= int(template_info["materials"]):
                raise ValueError(f"Indeks material target di luar rentang: {target_index}.")
            meshes_to_write.extend(
                (limited_part, target_index)
                for limited_part in _split_source_mesh_by_vertex_limit(mesh_part)
            )
    if len(meshes_to_write) > 0xFFFF:
        raise ValueError("Jumlah mesh setelah pemisahan material melampaui batas MOD.")

    template_data, scales, offsets = _adapt_position_quantization(
        template_data,
        template_info,
        meshes_to_write,
    )
    template_info = parse_mod(template_data)
    target_bones = template_info["bone_table"]
    target_bone_id = int(target_bones[0]["id"])
    vertex_buffer = bytearray()
    index_values: list[int] = []
    mesh_records = []
    envelope_records = []
    expected_positions = []
    total_vertices = 0
    total_triangles = 0
    vertex_format = (
        int(basis_mesh["format"]) if use_template_vertex_format else 0xD877801B
    )
    stride = int(basis_mesh["stride"]) if use_template_vertex_format else 32
    occlusion_offset = 11

    for mesh_index, (mesh, target_material_index) in enumerate(meshes_to_write):
        is_charge_aura = mesh.get("_weaponmod_charge_aura") is True
        if is_charge_aura and charge_aura_template_mesh is None:
            raise ValueError("Overlay aura memerlukan mesh additive khusus dari MOD template.")
        if (
            is_charge_aura
            and target_material_index != int(charge_aura_template_mesh["material"])
        ):
            raise ValueError(
                "Overlay aura tidak dipetakan ke material additive bawaan MOD."
            )
        mesh_template = charge_aura_template_mesh if is_charge_aura else basis_mesh
        mesh_template_record = (
            struct.unpack_from(
                "<HHIIIIIIIIBBHHHI",
                template_data,
                int(template_info["meshes_offset"]) + int(mesh_template["id"]) * 48,
            )
            if is_charge_aura
            else basis_record
        )
        mesh_vertex_format = (
            int(mesh_template["format"]) if is_charge_aura else vertex_format
        )
        mesh_stride = int(mesh_template["stride"]) if is_charge_aura else stride
        name = str(mesh.get("name", f"Mesh_{mesh_index:03d}"))
        positions = np.asarray(mesh.get("positions"), dtype=np.float64)
        normals = np.asarray(mesh.get("normals"), dtype=np.float64)
        uv_values = np.asarray(mesh.get("uv"), dtype=np.float64)
        weights = mesh.get("bone_weights")
        triangles = mesh.get("triangles")
        if (
            positions.ndim != 2 or positions.shape[1] != 3
            or normals.shape != positions.shape
            or uv_values.shape != (len(positions), 2)
            or not isinstance(weights, list) or len(weights) != len(positions)
            or not isinstance(triangles, list) or not triangles
            or not np.isfinite(positions).all()
            or not np.isfinite(normals).all()
            or not np.isfinite(uv_values).all()
        ):
            raise ValueError(f"{name}: posisi, normal, UV, weight, atau triangle tidak valid.")
        # Tangent dan handedness dihitung dari UV yang benar-benar disimpan.
        uv_values = _to_game_uvs(uv_values, flip_v)
        if len(positions) > MOD_MAX_MESH_VERTICES:
            raise ValueError(f"{name}: vertex count melampaui batas MOD.")
        for triangle in triangles:
            if (
                not isinstance(triangle, list)
                or len(triangle) != 3
                or any(
                    isinstance(index, bool)
                    or not isinstance(index, int)
                    or index < 0
                    or index >= len(positions)
                    for index in triangle
                )
            ):
                raise ValueError(f"{name}: indeks triangle di luar rentang.")

        vertex_bones = []
        for vertex_index, influences in enumerate(weights):
            if not isinstance(influences, list):
                raise ValueError(f"{name} vertex {vertex_index}: weight tidak valid.")
            active = []
            for influence in influences:
                if not isinstance(influence, list) or len(influence) != 2:
                    raise ValueError(
                        f"{name} vertex {vertex_index}: weight tidak valid."
                    )
                target_index, raw_weight = influence
                if isinstance(target_index, bool) or not isinstance(target_index, int):
                    raise ValueError(
                        f"{name} vertex {vertex_index}: indeks bone target tidak valid."
                    )
                weight = float(raw_weight)
                if not np.isfinite(weight) or weight < 0:
                    raise ValueError(
                        f"{name} vertex {vertex_index}: nilai weight tidak valid."
                    )
                if weight > 1e-6:
                    active.append((target_index, weight))
            if len(active) != 1 or abs(active[0][1] - 1.0) > 1e-4:
                raise ValueError(
                    f"{name} vertex {vertex_index}: proof-of-concept writer hanya "
                    "mendukung satu influence penuh per vertex."
                )
            target_index = active[0][0]
            if target_index < 0 or target_index >= len(target_bones):
                raise ValueError(
                    f"{name} vertex {vertex_index}: indeks bone target di luar rentang."
                )
            target_bone_id_for_vertex = int(target_bones[target_index]["id"])
            if not 0 <= target_bone_id_for_vertex <= 0xFFFF:
                raise ValueError(
                    f"{name} vertex {vertex_index}: ID bone target di luar rentang."
                )
            vertex_bones.append(target_bone_id_for_vertex)

        tangents = _pack_weapon_tangents(positions, normals, uv_values, triangles)
        sample_mesh = mesh_template
        sample_offset = (
            int(template_info["vertex_buffer_offset"])
            + int(sample_mesh["stream_offset"])
            + int(sample_mesh["vertex_start"]) * int(sample_mesh["stride"])
        )
        if is_charge_aura:
            if charge_aura_vertex_attributes is None:
                raise ValueError("Atribut vertex mesh aura template tidak tersedia.")
            occlusion, vertex_color = charge_aura_vertex_attributes
        else:
            occlusion = template_data[sample_offset + occlusion_offset]
            vertex_color = b""
        mesh_vertex_offset = len(vertex_buffer)
        game_positions = np.empty_like(positions)
        for vertex_index, (point, normal, uv, tangent) in enumerate(
            zip(positions, normals, uv_values, tangents)
        ):
            game_point = (float(point[0]), float(point[2]), -float(point[1]))
            game_positions[vertex_index] = game_point
            quantized = tuple(
                int(round((game_point[axis] - offsets[axis]) / scales[axis]))
                for axis in range(3)
            )
            if any(value < -32768 or value > 32767 for value in quantized):
                raise ValueError(
                    f"{name} vertex {vertex_index}: posisi di luar rentang quantization template."
                )
            encoded_normal = np.clip(np.rint(normal * 127.0), -127, 127).astype(np.int8)
            encoded_tangent = np.clip(np.rint(tangent * 127.0), -127, 127).astype(np.int8)
            try:
                uv_bytes = struct.pack("<2e", float(uv[0]), float(uv[1]))
            except (OverflowError, struct.error) as error:
                raise ValueError(f"{name} vertex {vertex_index}: UV tidak dapat dienkode.") from error
            record = bytearray(mesh_stride)
            struct.pack_into("<3hH", record, 0, *quantized, vertex_bones[vertex_index])
            record[8:11] = encoded_normal.tobytes()
            record[occlusion_offset] = occlusion
            record[12:16] = encoded_tangent.tobytes()
            record[16:20] = uv_bytes
            if mesh_vertex_format == 0xD877801B:
                for channel in range(1, 4):
                    struct.pack_into("<2e", record, 16 + channel * 4, 0.0, 0.0)
            elif mesh_vertex_format == 0xCBF6C01A:
                record[20:24] = vertex_color
            vertex_buffer.extend(record)

        index_start = len(index_values)
        for triangle in triangles:
            index_values.extend(triangle)
            index_values.append(0xFFFF)
        index_count_mesh = len(index_values) - index_start
        data0 = (
            (int(mesh_template["group"]) & 0xFFF)
            | ((target_material_index & 0xFFF) << 12)
            | ((int(mesh_template["lod"]) & 0xFF) << 24)
        )
        mesh_data1 = (
            int(mesh_template_record[3])
            & ~((0x1F << 3) | (0xFF << 16))
        ) | (1 << 3) | (mesh_stride << 16)
        mesh_record_tail = (
            (
                int(mesh_template_record[9]),
                int(mesh_template_record[10]),
                int(mesh_template_record[11]),
                int(mesh_template_record[12]),
                int(mesh_template_record[13]),
                len(positions) - 1,
                int(mesh_template_record[15]),
            )
            if is_charge_aura
            else (0, 0, 1, mesh_index, 0, len(positions) - 1, int(basis_record[15]))
        )
        mesh_records.append(struct.pack(
            "<HHIIIIIIIIBBHHHI",
            int(mesh_template["draw_mode"]),
            len(positions),
            data0,
            mesh_data1,
            0,
            mesh_vertex_offset,
            mesh_vertex_format,
            index_start,
            index_count_mesh,
            *mesh_record_tail,
        ))
        envelope_records.append(_build_weapon_envelope(target_bone_id, game_positions))
        expected_positions.append(positions)
        total_vertices += len(positions)
        total_triangles += len(triangles)

    if total_vertices > 0xFFFFFFFF or len(index_values) > 0xFFFFFFFF:
        raise ValueError("Jumlah vertex atau index melampaui batas header MOD.")
    index_buffer = struct.pack(f"<{len(index_values)}H", *index_values)
    mesh_table = b"".join(mesh_records)
    envelope_data = b"".join(envelope_records)
    prefix = bytearray(template_data[:int(template_info["meshes_offset"])])
    vertex_offset = len(prefix) + len(mesh_table) + len(envelope_data)
    index_offset = vertex_offset + len(vertex_buffer)
    data_end = index_offset + len(index_buffer)
    tail = template_data[int(template_info["data_end"]):]
    output = prefix + mesh_table + envelope_data + vertex_buffer + index_buffer + tail
    struct.pack_into(
        "<HHHIII",
        output,
        6,
        int(template_info["bones"]),
        len(mesh_records),
        int(template_info["materials"]),
        total_vertices,
        len(index_values),
        total_triangles,
    )
    struct.pack_into("<I", output, 0x80, len(envelope_records))
    struct.pack_into(
        "<10I",
        output,
        0x18,
        len(vertex_buffer),
        output_texture_count,
        int(template_info["groups"]),
        int(template_info["bones_offset"]),
        int(template_info["groups_offset"]),
        int(template_info["materials_offset"]),
        int(template_info["meshes_offset"]),
        vertex_offset,
        index_offset,
        data_end,
    )

    rebuilt = bytes(output)
    rebuilt_info = parse_mod(rebuilt)
    if (
        rebuilt_info["meshes"] != len(meshes_to_write)
        or rebuilt_info["vertices"] != total_vertices
        or rebuilt_info["indices"] != len(index_values)
        or rebuilt_info["texture_count"] != output_texture_count
        or rebuilt_info["bone_table"] != template_info["bone_table"]
    ):
        raise ValueError("Validasi struktur MOD hasil rebuild gagal.")
    decoded = decode_mod_positions(rebuilt)
    quantization_tolerance = max(scales) * 0.51
    for mesh_index, expected in enumerate(expected_positions):
        actual = np.asarray(decoded[f"Mesh_{mesh_index:03d}"], dtype=np.float64)
        if actual.shape != expected.shape or not np.allclose(
            actual, expected, rtol=0.0, atol=quantization_tolerance
        ):
            raise ValueError(f"Validasi posisi hasil encode gagal pada mesh {mesh_index}.")

    _atomic_write(destination, rebuilt, force=force)
    return len(mesh_records), total_vertices


def build_weapon_assets_from_json(
    retargeted_json: Path,
    destination: Path,
    mrl_template: Path,
    mrl_output: Path,
    archive_mrl_path: str,
    archive_texture_prefix: str,
    assets_manifest: Path,
    material_index: int | None = None,
    force: bool = False,
    mask_mode: str = "auto",
    mask_images: dict[str, str] | None = None,
    material_classes: dict[str, str] | None = None,
    material_selection: str = "state",
    mod_texture_count: int | None = None,
    flip_v: bool = True,
    texture_compression: str = "template",
    texture_max_size: int | None = None,
    texture_binding: str = "append",
    aura_mesh_names: list[str] | None = None,
    aura_mesh_offsets: dict[str, float] | None = None,
) -> tuple[int, int, int]:
    """Bangun MOD + MRL + TEX kustom dari JSON retarget.

    mask_mode: ``auto`` (gambar ``<base>_s`` atau ``mask_images``, jika tidak ada slot A
        datar), ``neutral`` (selalu datar), ``keep`` (slot A template tidak disentuh).
    material_classes: nama material sumber -> ``opaque``/``alpha``/``blend``; menimpa
        deteksi alpha. Material opaque dipetakan ke material template opaque.
    material_selection: ``state`` (cocokkan kelas render material template) atau
        ``sequential`` (berurutan dari material basis, perilaku lama).
    mod_texture_count: nilai header texture_count MOD; None memakai nilai template.
    texture_compression: ``template``, ``auto``, ``bc1``, atau ``bc3`` untuk albedo.
    texture_max_size: batas sisi terpanjang albedo; None mempertahankan ukuran sumber.
    texture_binding: ``append`` menambah TEX ke ARC dan memakai slot albedo MRL asli
        yang aman; ``reuse`` mengganti payload TEX pada path MRL yang sudah ada dan
        dapat memindahkan selector albedo antar-slot yang aman.
    material_index: indeks material **MOD** awal (None = material mesh basis template).
        Material MOD dipetakan ke record MRL lewat hash nama; ``target_index`` pada
        manifest selalu indeks record MRL dan ``mod_material_index`` indeks tabel MOD.
    flip_v: tulis UV sebagai ``1 - V`` (JSON memakai V Blender; MOD memakai V dari atas).
    """
    if mask_mode not in ("auto", "neutral", "keep"):
        raise ValueError(f"mask_mode tidak dikenal: {mask_mode!r}.")
    if material_selection not in ("state", "sequential"):
        raise ValueError(f"material_selection tidak dikenal: {material_selection!r}.")
    if texture_binding not in ("append", "reuse"):
        raise ValueError(f"texture_binding tidak dikenal: {texture_binding!r}.")
    if texture_binding == "reuse" and mask_mode != "keep":
        raise ValueError(
            "Binding reuse mempertahankan MRL template; gunakan mask_mode='keep'. "
            "Untuk membuat atau mengganti mask, gunakan binding append."
        )
    if texture_compression not in ("template", "auto", "bc1", "bc3"):
        raise ValueError(f"Mode kompresi TEX tidak dikenal: {texture_compression!r}.")
    if texture_max_size is not None and (
        isinstance(texture_max_size, bool)
        or not isinstance(texture_max_size, int)
        or not 1 <= texture_max_size <= 0x1FFF
    ):
        raise ValueError("Dimensi maksimum TEX harus berada di antara 1 dan 8191.")
    mask_images = dict(mask_images or {})
    material_classes = dict(material_classes or {})
    aura_mesh_names = list(aura_mesh_names or [])
    aura_mesh_offsets = {} if aura_mesh_offsets is None else aura_mesh_offsets
    if not isinstance(aura_mesh_offsets, dict):
        raise ValueError("Offset mesh charge aura harus berupa object.")
    if any(not isinstance(name, str) or not name for name in aura_mesh_names):
        raise ValueError("Nama mesh charge aura harus berupa teks yang tidak kosong.")
    if len(set(aura_mesh_names)) != len(aura_mesh_names):
        raise ValueError("Nama mesh charge aura tidak boleh duplikat.")
    if any(not isinstance(name, str) or not name for name in aura_mesh_offsets):
        raise ValueError("Nama mesh untuk offset aura harus berupa teks.")
    if aura_mesh_offsets and not aura_mesh_names:
        raise ValueError("Offset aura memerlukan setidaknya satu mesh terpilih.")
    unknown_aura_offsets = set(aura_mesh_offsets) - set(aura_mesh_names)
    if unknown_aura_offsets:
        raise ValueError(
            "Offset aura hanya boleh ditentukan untuk mesh terpilih: "
            + ", ".join(sorted(unknown_aura_offsets))
        )
    effective_aura_mesh_offsets = {
        name: _normalize_charge_aura_surface_offset(
            aura_mesh_offsets.get(name, CHARGE_AURA_SURFACE_OFFSET),
            name,
        )
        for name in aura_mesh_names
    }
    if aura_mesh_names and material_selection != "state":
        raise ValueError(
            "Charge aura memerlukan --material-selection state agar shader asli "
            "dapat dipetakan dengan aman."
        )
    for class_name in material_classes.values():
        if class_name not in _CLASS_PREFERENCE:
            raise ValueError(
                f"Kelas material harus opaque, alpha, atau blend, bukan {class_name!r}."
            )
    payload = json.loads(retargeted_json.read_text(encoding="utf-8"))
    if payload.get("schema_version") != 1 or payload.get("coordinate_space") != "target_blender_rest":
        raise ValueError("Input harus JSON retargeted schema v1.")
    if payload.get("retargeting", {}).get("status") != "ready_for_mod_writer":
        raise ValueError("JSON belum melalui tahap retarget.")
    source_meshes = payload.get("meshes")
    if not isinstance(source_meshes, list) or not source_meshes:
        raise ValueError("JSON retarget tidak memiliki mesh.")
    charge_aura_meshes = (
        _make_charge_aura_meshes(
            source_meshes,
            aura_mesh_names,
            effective_aura_mesh_offsets,
        )
        if aura_mesh_names else []
    )
    if charge_aura_meshes:
        aura_images = {
            str(Path(str(mesh["material_textures"][0])).resolve()).casefold()
            for mesh in charge_aura_meshes
        }
        if len(aura_images) != 1:
            raise ValueError(
                "Semua mesh charge aura yang dipilih harus memakai Base Color image "
                "yang sama."
            )
        if any(
            name == CHARGE_AURA_SOURCE_MATERIAL
            for mesh in source_meshes
            for name in mesh.get("materials", [])
        ):
            raise ValueError(
                f"Nama material sumber {CHARGE_AURA_SOURCE_MATERIAL!r} sudah dipakai."
            )
        source_meshes.extend(charge_aura_meshes)
        payload["meshes"] = source_meshes

    template_path = Path(str(payload.get("template", "")))
    if not template_path.is_file():
        raise FileNotFoundError(f"MOD template tidak ditemukan: {template_path}")
    if not mrl_template.is_file():
        raise FileNotFoundError(f"MRL template tidak ditemukan: {mrl_template}")
    if destination.resolve() == template_path.resolve():
        raise ValueError("MOD output tidak boleh menimpa MOD template.")
    if mrl_output.resolve() == mrl_template.resolve():
        raise ValueError("MRL output tidak boleh menimpa MRL template.")

    template_info = parse_mod(template_path.read_bytes())
    mrl_data = mrl_template.read_bytes()
    mrl_info = parse_mrl(mrl_data)
    if int(mrl_info["materials"]) != int(template_info["materials"]):
        raise ValueError("Jumlah material MRL tidak cocok dengan MOD template.")
    work_root = next(
        (parent for parent in template_path.parents if (parent / MANIFEST_NAME).is_file()),
        None,
    )
    if work_root is None:
        raise ValueError("MOD template tidak berada di dalam folder hasil ekstrak ARC.")
    original_mrl_path = template_path.with_suffix(".mrl")
    if mrl_output.resolve() == original_mrl_path.resolve():
        raise ValueError("MRL output tidak boleh menimpa MRL di folder hasil ekstrak ARC.")

    basis_mesh, _ = _select_writer_basis_mesh(template_info)
    first_target_material = (
        int(basis_mesh["material"]) if material_index is None else material_index
    )
    if (
        isinstance(first_target_material, bool)
        or not isinstance(first_target_material, int)
        or not 0 <= first_target_material < int(template_info["materials"])
    ):
        raise ValueError(f"Indeks material target di luar rentang: {first_target_material}.")

    warnings: list[str] = []
    selection_notes: list[dict[str, object]] = []
    states = read_mrl_material_states(mrl_data)

    # Mesh di MOD menunjuk material lewat indeks tabel MOD, sedangkan binding tekstur
    # ada di record MRL. Keduanya dihubungkan lewat hash nama dan urutannya bisa beda.
    material_count = int(template_info["materials"])
    mod_material_name_list = mod_material_names(template_path.read_bytes())
    mod_to_mrl = mod_to_mrl_material_map(template_path.read_bytes(), mrl_data)
    if mod_to_mrl is None:
        if aura_mesh_names:
            raise ValueError(
                "Charge aura memerlukan pemetaan material MOD ke MRL yang valid."
            )
        mod_to_mrl = list(range(material_count))
        warnings.append(
            "Material MOD tidak dapat dipetakan ke MRL lewat hash nama; diasumsikan urutan "
            "sama. Tekstur bisa terikat ke material yang salah."
        )
    mrl_to_mod = {mrl_index: mod_index for mod_index, mrl_index in enumerate(mod_to_mrl)}
    aura_mod_index = None
    aura_mrl_index = None
    aura_template_mesh_id = None
    if aura_mesh_names:
        aura_material_indices = [
            index for index, name in enumerate(mod_material_name_list)
            if name.startswith(b"XfB_W__") and name.endswith(b"_add_")
        ]
        if len(aura_material_indices) != 1:
            raise ValueError(
                "MOD template harus memiliki tepat satu material charge aura "
                "bernama XfB_W__*_add_."
            )
        aura_mod_index = aura_material_indices[0]
        aura_mrl_index = mod_to_mrl[aura_mod_index]
        aura_mesh_candidates = [
            mesh for mesh in template_info["mesh_table"]
            if int(mesh["material"]) == aura_mod_index
            and int(mesh["index_count"]) > 0
        ]
        if not aura_mesh_candidates:
            raise ValueError(
                "MOD template tidak memiliki geometri untuk material charge aura."
            )
        aura_signatures = {
            (
                int(mesh["draw_mode"]),
                int(mesh["group"]),
                int(mesh["lod"]),
            )
            for mesh in aura_mesh_candidates
        }
        if len(aura_signatures) != 1:
            raise ValueError(
                "MOD template memiliki beberapa jenis geometri charge aura yang "
                "belum dapat dipetakan."
            )
        aura_template_mesh_id = int(aura_mesh_candidates[0]["id"])

    # ``state``: perencanaan dalam ruang indeks MRL. ``sequential``: ruang indeks MOD.
    first_target_plan = (
        mod_to_mrl[first_target_material]
        if material_selection == "state"
        else first_target_material
    )
    if material_selection == "state" and aura_mesh_names:
        def selector(unique_materials):
            aura_indices = [
                index for index, material in enumerate(unique_materials)
                if material["name"] == CHARGE_AURA_SOURCE_MATERIAL
            ]
            if len(aura_indices) != 1:
                raise ValueError("Material charge aura tidak dapat dipetakan secara unik.")
            regular_indices = [
                index for index in range(len(unique_materials))
                if index not in aura_indices
            ]
            regular_targets = _select_template_materials(
                [unique_materials[index] for index in regular_indices],
                states,
                first_target_plan,
                material_classes,
                selection_notes,
                warnings,
                reserved_targets={aura_mrl_index},
            )
            targets = [aura_mrl_index] * len(unique_materials)
            for index, target in zip(regular_indices, regular_targets):
                targets[index] = target
            selection_notes.append({
                "name": CHARGE_AURA_SOURCE_MATERIAL,
                "class": "native_charge_aura",
                "class_reason": "shader additive bawaan MOD",
                "target_class": str(states[aura_mrl_index]["render_class"]),
                "class_fallback": False,
            })
            return targets
    else:
        selector = (
            (
                lambda unique_materials: _select_template_materials(
                    unique_materials,
                    states,
                    first_target_plan,
                    material_classes,
                    selection_notes,
                    warnings,
                )
            )
            if material_selection == "state"
            else None
        )
    materials, mesh_assignments = _source_material_texture_plan(
        source_meshes,
        first_target_plan,
        target_selector=selector,
    )
    if materials and max(
        int(material["target_index"]) for material in materials
    ) >= material_count:
        raise ValueError(
            "Jumlah material sumber melebihi slot material pada MOD/MRL template."
        )
    if material_selection == "state":
        plan_to_mrl, plan_to_mod = (lambda index: index), (lambda index: mrl_to_mod[index])
    else:
        plan_to_mrl, plan_to_mod = (lambda index: mod_to_mrl[index]), (lambda index: index)
    for material in materials:
        plan_index = int(material["target_index"])
        material["mod_index"] = plan_to_mod(plan_index)
        material["target_index"] = plan_to_mrl(plan_index)  # selalu indeks record MRL
    mesh_assignments = [[plan_to_mod(index) for index in row] for row in mesh_assignments]

    manifest = json.loads((work_root / MANIFEST_NAME).read_text(encoding="utf-8"))
    normalized_mrl_path = _safe_relative_path(archive_mrl_path).as_posix()
    mrl_record = next(
        (
            record for record in manifest.get("entries", [])
            if _safe_relative_path(str(record["path"])).as_posix() == normalized_mrl_path
            and int(record["type_hash"]) == EXTENSION_TYPES[".mrl"]
        ),
        None,
    )
    if mrl_record is None or (
        work_root / _safe_relative_path(str(mrl_record["file"]))
    ).resolve() != original_mrl_path.resolve():
        raise ValueError("MRL archive path tidak cocok dengan MOD template yang dipilih.")
    expected_prefix = PurePosixPath(normalized_mrl_path).parent
    if not mrl_info["texture_paths"]:
        raise ValueError("MRL template tidak memiliki TEX untuk dijadikan template encoding.")
    tex_template_path = work_root / _safe_relative_path(
        str(mrl_info["texture_paths"][0]).replace("\\", "/")
    ).with_suffix(".tex")
    if not tex_template_path.is_file():
        raise FileNotFoundError(f"TEX template MRL tidak ditemukan: {tex_template_path}")

    archive_prefix = PurePosixPath(archive_texture_prefix.replace("\\", "/"))
    if (
        not archive_prefix.parts
        or archive_prefix.is_absolute()
        or archive_prefix != expected_prefix
        or any(
            part in ("", ".", "..") for part in archive_prefix.parts
        )
    ):
        raise ValueError(f"Folder entry TEX ARC tidak aman: {archive_texture_prefix!r}")

    existing_arc_entries = {
        (
            _safe_relative_path(str(record["path"])).as_posix(),
            int(record["type_hash"]),
        )
        for record in manifest.get("entries", [])
    }
    archive_stem = PurePosixPath(normalized_mrl_path).name
    texture_paths: list[str] = []
    texture_payloads: list[tuple[str, Path, bytes]] = []
    replaced_texture_payloads: dict[str, tuple[tuple, Path, bytes]] = {}
    texture_by_key: dict[tuple, int] = {}
    material_texture_indices: dict[int, int] = {}
    mask_texture_indices: dict[int, int] = {}
    mask_report: dict[int, dict[str, object]] = {}
    reuse_slots_by_material: dict[int, int] = {}
    if texture_binding == "reuse":
        texture_group_by_key: dict[tuple[str, str | int], int] = {}
        material_texture_groups: dict[int, int] = {}
        for material in materials:
            target_index = int(material["target_index"])
            texture_value = material["texture_path"]
            if texture_value:
                group_key = ("image", str(Path(str(texture_value)).resolve()).casefold())
            else:
                group_key = ("flat", target_index)
            texture_group = texture_group_by_key.setdefault(
                group_key,
                len(texture_group_by_key),
            )
            material_texture_groups[target_index] = texture_group
        reuse_texture_slots = _allocate_mrl_albedo_slots(
            mrl_data,
            mod_material_name_list,
            mrl_to_mod,
            material_texture_groups,
        )
        reuse_slots_by_material = {
            material_index: reuse_texture_slots[texture_group]
            for material_index, texture_group in material_texture_groups.items()
        }

    def register_texture(key: tuple, resource_name: str, build_payload: Callable[[], bytes]) -> int:
        existing_index = texture_by_key.get(key)
        if existing_index is not None:
            return existing_index
        archive_path = (archive_prefix / resource_name).as_posix()
        if (archive_path, EXTENSION_TYPES[".tex"]) in existing_arc_entries:
            raise ValueError(f"Entry TEX sudah ada di ARC: {archive_path}")
        if any(path == archive_path for path, _, _ in texture_payloads):
            raise ValueError(f"Nama TEX tambahan bentrok: {archive_path}")
        texture_payload = build_payload()
        texture_index = len(texture_paths)
        texture_by_key[key] = texture_index
        texture_paths.append(archive_path.replace("/", "\\"))
        texture_payloads.append(
            (archive_path, destination.parent / f"{resource_name}.tex", texture_payload)
        )
        return texture_index

    def register_replaced_texture(
        archive_path: str,
        key: tuple,
        resource_name: str,
        build_payload: Callable[[], bytes],
    ) -> None:
        existing = replaced_texture_payloads.get(archive_path)
        if existing is not None:
            if existing[0] != key:
                raise ValueError(
                    f"Alokasi slot reuse memberi path TEX yang sama ke gambar berbeda: "
                    f"{archive_path}."
                )
            return
        output_path = destination.parent / f"{resource_name}_replacement.tex"
        replaced_texture_payloads[archive_path] = (key, output_path, build_payload())

    has_albedo_image = False
    for material in materials:
        texture_value = material["texture_path"]
        target_index = int(material["target_index"])
        template_albedo_slot = states[target_index]["albedo_slot"]
        albedo_slot = template_albedo_slot
        replacement_archive_path = None
        reused_albedo_template = None
        if texture_binding == "reuse":
            albedo_slot = reuse_slots_by_material[target_index]
            replacement_archive_path = _safe_relative_path(
                str(mrl_info["texture_paths"][albedo_slot - 1]).replace("\\", "/")
            ).as_posix()
            if (
                replacement_archive_path,
                EXTENSION_TYPES[".tex"],
            ) not in existing_arc_entries:
                raise ValueError(
                    f"Path albedo MRL tidak memiliki entry TEX di ARC: "
                    f"{replacement_archive_path}"
                )
            reused_albedo_template = work_root / _safe_relative_path(
                replacement_archive_path
            ).with_suffix(".tex")
            if not reused_albedo_template.is_file():
                raise FileNotFoundError(
                    f"TEX albedo template tidak ditemukan: {reused_albedo_template}"
                )
        albedo_template = _template_texture_path(
            work_root,
            mrl_info["texture_paths"],
            template_albedo_slot,
        )
        if albedo_template is None or not albedo_template.is_file():
            albedo_template = tex_template_path
        if not texture_value:
            # Tanpa ini material tetap memakai albedo lama template (tekstur lama
            # "menempel" di mesh). Isi dengan putih datar dan beri peringatan.
            warnings.append(
                f"Material {material['name']!r} tidak punya base-color image; albedo diisi "
                "putih datar agar tekstur lama template tidak menempel. Periksa koneksi "
                "Base Color material ini di Blender."
            )
            key = ("albedo-flat", str(albedo_template.resolve()).casefold())
            build_payload = lambda template=albedo_template: encode_tex_rgba(
                np.full((MASK_FLAT_TEXTURE_SIZE, MASK_FLAT_TEXTURE_SIZE, 4), 255, dtype=np.uint8),
                template,
            )
            resource_name = f"{archive_stem}_custom_tex_{target_index:02d}"
            if replacement_archive_path is None:
                material_texture_indices[target_index] = register_texture(
                    key,
                    resource_name,
                    build_payload,
                )
            else:
                register_replaced_texture(
                    replacement_archive_path,
                    key,
                    resource_name,
                    build_payload,
                )
            continue
        has_albedo_image = True
        source_texture = Path(str(texture_value))
        if not source_texture.is_file():
            raise FileNotFoundError(
                f"Base-color image material {material['name']!r} tidak ditemukan: "
                f"{source_texture}"
            )
        key = (
            "albedo",
            str(source_texture.resolve()).casefold(),
            str(albedo_template.resolve()).casefold(),
        )
        build_payload = lambda image=source_texture, template=albedo_template: encode_tex_image(
            image,
            template,
            compression=texture_compression,
            max_dimension=texture_max_size,
        )
        resource_name = f"{archive_stem}_custom_tex_{target_index:02d}"
        if replacement_archive_path is None:
            texture_index = register_texture(key, resource_name, build_payload)
            material_texture_indices[target_index] = texture_index
        else:
            register_replaced_texture(
                replacement_archive_path,
                key,
                resource_name,
                build_payload,
            )

    if not has_albedo_image:
        raise ValueError(
            "Tidak ditemukan base-color image yang terhubung ke material sumber. "
            "Pastikan material memiliki Image Texture pada input Base Color."
        )

    for material in materials:
        target_index = int(material["target_index"])
        if mask_mode == "keep":
            mask_report[target_index] = {"source": "keep"}
            continue
        mask_slot = states[target_index]["mask_slot"]
        if not mask_slot:
            mask_report[target_index] = {
                "source": "unused",
                "note": "material template tidak memakai slot A",
            }
            continue
        if not mod_material_uses_a_map(mod_material_name_list[int(material["mod_index"])]):
            mask_report[target_index] = {
                "source": "unused",
                "note": "shader material (nama tanpa 'A') tidak memakai peta A; slot dibiarkan",
            }
            continue
        mask_template = _template_texture_path(work_root, mrl_info["texture_paths"], mask_slot)
        if mask_template is None or not mask_template.is_file():
            warnings.append(
                f"Material {material['name']!r}: TEX slot A template tidak ditemukan; "
                "slot A dibiarkan seperti template."
            )
            mask_report[target_index] = {"source": "keep", "note": "TEX slot A template hilang"}
            continue

        mask_image: Path | None = None
        if mask_mode == "auto":
            explicit = mask_images.get(str(material["name"]))
            if explicit:
                mask_image = Path(explicit)
                if not mask_image.is_file():
                    raise FileNotFoundError(
                        f"Gambar mask material {material['name']!r} tidak ditemukan: {mask_image}"
                    )
            elif material["texture_path"]:
                mask_image = _find_mask_image(Path(str(material["texture_path"])))

        if mask_image is not None:
            mask_index = register_texture(
                (
                    "mask",
                    str(mask_image.resolve()).casefold(),
                    str(mask_template.resolve()).casefold(),
                ),
                f"{archive_stem}_custom_mask_{target_index:02d}",
                lambda image=mask_image, template=mask_template: encode_tex_image(
                    image, template, grayscale=True
                ),
            )
            mask_report[target_index] = {"source": "image", "image": str(mask_image)}
        else:
            level = _template_mask_level(mask_template)
            mask_index = register_texture(
                ("flat", level, str(mask_template.resolve()).casefold()),
                f"{archive_stem}_custom_mask_flat_{level:03d}",
                lambda value=level, template=mask_template: encode_tex_rgba(
                    np.full((MASK_FLAT_TEXTURE_SIZE, MASK_FLAT_TEXTURE_SIZE, 4), value, dtype=np.uint8),
                    template,
                ),
            )
            mask_report[target_index] = {"source": "flat", "level": level}
            if mask_mode == "auto":
                warnings.append(
                    f"Material {material['name']!r}: tidak ada gambar mask "
                    f"('<base>_s' atau --mask-image); slot A diisi tekstur datar level {level}."
                )
        mask_texture_indices[target_index] = mask_index

    albedo_slots_by_material: dict[int, int] = {}
    if texture_binding == "reuse":
        albedo_slots_by_material = reuse_slots_by_material
        updated_mrl = _set_mrl_albedo_slots(
            mrl_data,
            reuse_slots_by_material,
        )
    else:
        texture_slots = _allocate_mrl_albedo_slots(
            mrl_data,
            mod_material_name_list,
            mrl_to_mod,
            material_texture_indices,
        )
        updated_mrl = _bind_mrl_existing_albedo_slots(
            mrl_data,
            texture_paths,
            material_texture_indices,
            texture_slots,
        )
        albedo_slots_by_material = {
            material_index: texture_slots[texture_index]
            for material_index, texture_index in material_texture_indices.items()
        }
        remaining_indices = [
            index for index in range(len(texture_paths))
            if index not in texture_slots
        ]
        remaining_index_map = {
            texture_index: append_index
            for append_index, texture_index in enumerate(remaining_indices)
        }
        if any(
            texture_index not in remaining_index_map
            for texture_index in mask_texture_indices.values()
        ):
            raise ValueError(
                "Tekstur albedo dan mask tidak dapat berbagi slot MRL hasil remap."
            )
        if remaining_indices:
            updated_mrl = append_mrl_textures(
                updated_mrl,
                [texture_paths[index] for index in remaining_indices],
                {},
                {
                    material_index: remaining_index_map[texture_index]
                    for material_index, texture_index in mask_texture_indices.items()
                },
            )
    with tempfile.TemporaryDirectory() as temporary_directory:
        build_input = retargeted_json
        if charge_aura_meshes:
            build_input = Path(temporary_directory) / "retargeted_with_charge_aura.json"
            build_input.write_text(
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                encoding="utf-8",
            )
        temporary_mod = Path(temporary_directory) / destination.name
        mesh_count, vertex_count = build_weapon_mod_from_json(
            build_input,
            temporary_mod,
            material_index=material_index,
            material_assignments=mesh_assignments,
            texture_count=mod_texture_count,
            flip_v=flip_v,
            charge_aura_template_mesh_id=aura_template_mesh_id,
        )
        mod_payload = temporary_mod.read_bytes()

    notes_by_name = {str(note["name"]): note for note in selection_notes}
    material_plan = []
    for material in materials:
        entry: dict[str, object] = {
            "name": material["name"],
            "target_index": int(material["target_index"]),
            "mrl_material_index": int(material["target_index"]),
            "mod_material_index": int(material["mod_index"]),
            "albedo_image": material["texture_path"],
        }
        entry.update({
            key: value
            for key, value in notes_by_name.get(str(material["name"]), {}).items()
            if key != "name"
        })
        entry["mask"] = mask_report.get(int(material["target_index"]))
        entry["mrl_albedo_slot"] = albedo_slots_by_material.get(
            int(material["target_index"]),
            states[int(material["target_index"])]["albedo_slot"],
        )
        material_plan.append(entry)
    for message in warnings:
        print(f"Peringatan: {message}", file=sys.stderr)

    output_paths = [destination, mrl_output, assets_manifest]
    output_paths.extend(path for _, path, _ in texture_payloads)
    output_paths.extend(item[1] for item in replaced_texture_payloads.values())
    if not force:
        existing = [path for path in output_paths if path.exists()]
        if existing:
            raise FileExistsError(
                "Output tekstur weapon sudah ada; gunakan --force atau nama baru: "
                + ", ".join(str(path) for path in existing)
            )

    _atomic_write(destination, mod_payload, force=force)
    _atomic_write(mrl_output, updated_mrl, force=force)
    for _, texture_output, texture_payload in texture_payloads:
        _atomic_write(texture_output, texture_payload, force=force)
    for _, texture_output, texture_payload in replaced_texture_payloads.values():
        _atomic_write(texture_output, texture_payload, force=force)
    manifest_payload = {
        "schema_version": 1,
        "archive_mrl_path": _safe_relative_path(archive_mrl_path).as_posix(),
        "mrl_output": str(mrl_output.resolve()),
        "added_textures": [
            {"archive_path": archive_path, "file": str(path.resolve())}
            for archive_path, path, _ in texture_payloads
        ],
        "replaced_textures": [
            {"archive_path": archive_path, "file": str(path.resolve())}
            for archive_path, (_, path, _) in replaced_texture_payloads.items()
        ],
        "texture_binding": texture_binding,
        "texture_count": len(texture_paths) + len(replaced_texture_payloads),
        "mod_texture_count": parse_mod(mod_payload)["texture_count"],
        "mask_mode": mask_mode,
        "material_selection": material_selection,
        "texture_compression": texture_compression,
        "texture_max_size": texture_max_size,
        "mrl_texture_table_count": parse_mrl(updated_mrl)["textures"],
        "charge_aura_mesh_offsets": effective_aura_mesh_offsets,
        "material_plan": material_plan,
        "warnings": warnings,
    }
    _atomic_write(
        assets_manifest,
        (json.dumps(manifest_payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
        force=force,
    )
    return mesh_count, vertex_count, len(texture_paths) + len(replaced_texture_payloads)


def _cmd_arc_unpack(args: argparse.Namespace) -> None:
    count = unpack_arc(args.input, args.output, args.force)
    print(f"{count} entry diekstrak ke {args.output}")


def _cmd_arc_pack(args: argparse.Namespace) -> None:
    count = pack_arc(
        args.input,
        args.output,
        args.force,
        replace_entry=args.replace_entry,
        replacement_mod=args.replacement_mod,
        replace_files=[
            (entry_path, Path(replacement_file))
            for entry_path, replacement_file in (args.replace_file or [])
        ],
        add_files=[
            (entry_path, Path(added_file))
            for entry_path, added_file in (args.add_file or [])
        ],
        atlas_builds=[
            (mod_entry, Path(mod_file), Path(assets_manifest))
            for mod_entry, mod_file, assets_manifest in (args.atlas_build or [])
        ],
    )
    print(f"{count} entry dikemas ke {args.output}")


def _cmd_mrl_info(args: argparse.Namespace) -> None:
    print(json.dumps(parse_mrl(args.input.read_bytes()), indent=2))


def _cmd_mrl_replace_texture(args: argparse.Namespace) -> None:
    payload = replace_mrl_texture_path(
        args.input.read_bytes(), args.from_path, args.to_path
    )
    _atomic_write(args.output, payload, args.force)
    print(f"Referensi MRL diperbarui: {args.output}")


def _cmd_mrl_make_transparent(args: argparse.Namespace) -> None:
    payload = make_mrl_transparent(args.input.read_bytes())
    _atomic_write(args.output, payload, args.force)
    print(f"Material MRL diatur untuk alpha blending dan refleksi rendah: {args.output}")


def _cmd_tex_info(args: argparse.Namespace) -> None:
    info = parse_tex(args.input.read_bytes())
    result = {key: value for key, value in info.items() if key not in ("data", "offsets")}
    result["offsets"] = info["offsets"]
    result["format_name"] = GU_TEXTURE_FORMATS[int(info["format"])][0]
    print(json.dumps(result, indent=2))


def _cmd_tex_to_png(args: argparse.Namespace) -> None:
    info = parse_tex(args.input.read_bytes())
    image = decode_tex_mip(info, args.mip)
    if args.output.exists() and not args.force:
        raise FileExistsError(f"File sudah ada (gunakan --force untuk menimpa): {args.output}")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(image, mode="RGBA").save(args.output)
    print(f"{info['width']}x{info['height']} mip {args.mip} -> {args.output}")


def _cmd_png_to_tex(args: argparse.Namespace) -> None:
    payload = encode_tex_image(
        args.input,
        args.template,
        compression=args.compression,
        max_dimension=args.max_dimension,
    )
    _atomic_write(args.output, payload, args.force)
    print(f"TEX dibuat: {args.output}")


def _cmd_tex_set_opacity(args: argparse.Namespace) -> None:
    payload = apply_tex_opacity(args.input.read_bytes(), args.opacity / 100.0)
    _atomic_write(args.output, payload, args.force)
    print(f"Alpha TEX dikalikan {args.opacity:g}%: {args.output}")


def _cmd_mod_info(args: argparse.Namespace) -> None:
    info = parse_mod(args.input.read_bytes())
    print(json.dumps(info, indent=2))


def _cmd_mod_preview_json(args: argparse.Namespace) -> None:
    count = export_mod_preview_json(args.input, args.output, args.force)
    print(f"Geometri preview {count} mesh -> {args.output}")


def _cmd_mod_disable_meshes(args: argparse.Namespace) -> None:
    count = write_disabled_mod(args.input, args.output, args.force)
    print(f"Geometri dinonaktifkan pada {count} mesh -> {args.output}")


def _cmd_mod_patch(args: argparse.Namespace) -> None:
    patch_mod_positions(args.input, args.positions, args.output, args.force)
    print(f"MOD hasil patch vertex: {args.output}")


def _cmd_retarget_map_template(args: argparse.Namespace) -> None:
    create_bone_map_template(args.input, args.output, args.force)
    print(f"Template mapping tulang dibuat: {args.output}")


def _cmd_mod_retarget_json(args: argparse.Namespace) -> None:
    bone_count, scale = retarget_weapon_source_json(
        args.input,
        args.output,
        bone_mode=args.bone_mode,
        bone_map_path=args.bone_map,
        scale_mode=args.scale_mode,
        scale_factor=args.scale_factor,
        force=args.force,
    )
    print(
        f"Retarget JSON selesai: {bone_count} tulang, skala {scale:.6g}; "
        f"siap untuk writer MOD: {args.output}"
    )


def _parse_name_values(items: list[str] | None, option: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for item in items or []:
        name, separator, value = item.partition("=")
        if not separator or not name or not value:
            raise ValueError(f"{option} harus berformat NAMA=NILAI, bukan {item!r}.")
        result[name] = value
    return result


def _parse_charge_aura_mesh_offsets(items: list[str] | None) -> dict[str, float]:
    result: dict[str, float] = {}
    for item in items or []:
        name, separator, value = item.partition("=")
        if not separator or not name or not value:
            raise ValueError(
                f"--aura-mesh-offset harus berformat NAMA=OFFSET, bukan {item!r}."
            )
        if name in result:
            raise ValueError(f"Offset charge aura untuk mesh {name!r} duplikat.")
        try:
            parsed_value = float(value)
        except ValueError as error:
            raise ValueError(
                f"Offset charge aura untuk mesh {name!r} harus berupa angka."
            ) from error
        result[name] = _normalize_charge_aura_surface_offset(parsed_value, name)
    return result


def _cmd_mod_build_from_json(args: argparse.Namespace) -> None:
    aura_mesh_offsets = _parse_charge_aura_mesh_offsets(args.aura_mesh_offset)
    if args.mrl_template:
        if not args.archive_mrl_path or not args.archive_texture_prefix:
            raise ValueError(
                "Build bertekstur memerlukan --archive-mrl-path dan "
                "--archive-texture-prefix."
            )
        mrl_output = args.mrl_output or args.output.with_name(
            args.output.stem + "_custom.mrl"
        )
        assets_manifest = args.assets_manifest or args.output.with_suffix(".assets.json")
        meshes, vertices, texture_count = build_weapon_assets_from_json(
            args.input,
            args.output,
            args.mrl_template,
            mrl_output,
            args.archive_mrl_path,
            args.archive_texture_prefix,
            assets_manifest,
            material_index=args.material_index,
            force=args.force,
            mask_mode=args.mask_mode,
            mask_images=_parse_name_values(args.mask_image, "--mask-image"),
            material_classes=_parse_name_values(args.material_class, "--material-class"),
            material_selection=args.material_selection,
            texture_binding=args.texture_binding,
            mod_texture_count=args.mod_texture_count,
            flip_v=not args.no_flip_v,
            texture_compression=args.texture_compression,
            texture_max_size=args.texture_max_size,
            aura_mesh_names=args.aura_mesh,
            aura_mesh_offsets=aura_mesh_offsets,
        )
        print(
            f"MOD topology baru dibuat: {meshes} mesh, {vertices} vertex, "
            f"{texture_count} TEX -> {args.output}"
        )
        return

    if args.aura_mesh or aura_mesh_offsets:
        raise ValueError("Charge aura memerlukan --mrl-template untuk memakai shader bawaan.")
    meshes, vertices = build_weapon_mod_from_json(
        args.input,
        args.output,
        material_index=args.material_index,
        force=args.force,
        flip_v=not args.no_flip_v,
    )
    print(f"MOD topology baru dibuat: {meshes} mesh, {vertices} vertex -> {args.output}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    unpack = commands.add_parser("arc-unpack", help="ekstrak ARC dan tulis manifest untuk repack")
    unpack.add_argument("input", type=Path)
    unpack.add_argument("output", type=Path)
    unpack.add_argument("--force", action="store_true")
    unpack.set_defaults(run=_cmd_arc_unpack)

    pack = commands.add_parser("arc-pack", help="kemas kembali folder hasil arc-unpack")
    pack.add_argument("input", type=Path)
    pack.add_argument("output", type=Path)
    pack.add_argument("--replace-entry")
    pack.add_argument("--replacement-mod", type=Path)
    pack.add_argument(
        "--replace-file",
        nargs=2,
        action="append",
        metavar=("ARC_ENTRY", "FILE"),
        help="ganti entry ARC dengan file MOD/TEX/MRL; dapat diulang",
    )
    pack.add_argument(
        "--add-file",
        nargs=2,
        action="append",
        metavar=("ARC_ENTRY", "FILE"),
        help="tambahkan entry ARC baru dengan file MOD/TEX/MRL; dapat diulang",
    )
    pack.add_argument(
        "--atlas-build",
        nargs=3,
        action="append",
        metavar=("MOD_ENTRY", "MOD_FILE", "ASSETS_JSON"),
        help="sertakan build MOD untuk membuat atlas bersama; dapat diulang",
    )
    pack.add_argument("--force", action="store_true")
    pack.set_defaults(run=_cmd_arc_pack)

    mrl_info = commands.add_parser("mrl-info", help="tampilkan referensi tekstur MRL")
    mrl_info.add_argument("input", type=Path)
    mrl_info.set_defaults(run=_cmd_mrl_info)

    mrl_replace = commands.add_parser(
        "mrl-replace-texture",
        help="ganti satu path tekstur MRL dengan path ASCII yang sama panjang",
    )
    mrl_replace.add_argument("input", type=Path)
    mrl_replace.add_argument("output", type=Path)
    mrl_replace.add_argument("--from-path", required=True)
    mrl_replace.add_argument("--to-path", required=True)
    mrl_replace.add_argument("--force", action="store_true")
    mrl_replace.set_defaults(run=_cmd_mrl_replace_texture)

    mrl_transparent = commands.add_parser(
        "mrl-make-transparent",
        help="aktifkan alpha blending dan kurangi refleksi pada material MRL MHGU",
    )
    mrl_transparent.add_argument("input", type=Path)
    mrl_transparent.add_argument("output", type=Path)
    mrl_transparent.add_argument("--force", action="store_true")
    mrl_transparent.set_defaults(run=_cmd_mrl_make_transparent)

    tex_info = commands.add_parser("tex-info", help="tampilkan informasi TEX GU")
    tex_info.add_argument("input", type=Path)
    tex_info.set_defaults(run=_cmd_tex_info)

    tex_png = commands.add_parser("tex-to-png", help="decode TEX GU ke PNG")
    tex_png.add_argument("input", type=Path)
    tex_png.add_argument("output", type=Path)
    tex_png.add_argument("--mip", type=int, default=0)
    tex_png.add_argument("--force", action="store_true")
    tex_png.set_defaults(run=_cmd_tex_to_png)

    png_tex = commands.add_parser("png-to-tex", help="encode PNG ke TEX memakai template TEX")
    png_tex.add_argument("input", type=Path)
    png_tex.add_argument("output", type=Path)
    png_tex.add_argument("--template", required=True, type=Path)
    png_tex.add_argument(
        "--compression",
        choices=("template", "auto", "bc1", "bc3"),
        default="template",
        help="template=ikuti TEX template; auto=BC1 opaque/BC3 alpha",
    )
    png_tex.add_argument(
        "--max-dimension",
        type=int,
        help="batasi sisi terpanjang gambar sebelum encode; rasio aspek dipertahankan",
    )
    png_tex.add_argument("--force", action="store_true")
    png_tex.set_defaults(run=_cmd_png_to_tex)

    tex_opacity = commands.add_parser(
        "tex-set-opacity",
        help="kalikan alpha TEX BC3/RGBA8 tanpa mengubah blok warna",
    )
    tex_opacity.add_argument("input", type=Path)
    tex_opacity.add_argument("output", type=Path)
    tex_opacity.add_argument(
        "--opacity",
        type=float,
        required=True,
        help="opasitas setelah operasi, dalam persen (0 sampai 100)",
    )
    tex_opacity.add_argument("--force", action="store_true")
    tex_opacity.set_defaults(run=_cmd_tex_set_opacity)

    mod_info = commands.add_parser("mod-info", help="tampilkan informasi MOD MHGU v0xD4")
    mod_info.add_argument("input", type=Path)
    mod_info.set_defaults(run=_cmd_mod_info)

    mod_preview = commands.add_parser(
        "mod-preview-json",
        help="ekspor posisi dan triangle mesh MOD untuk preview Blender",
    )
    mod_preview.add_argument("input", type=Path)
    mod_preview.add_argument("output", type=Path)
    mod_preview.add_argument("--force", action="store_true")
    mod_preview.set_defaults(run=_cmd_mod_preview_json)

    mod_disable = commands.add_parser(
        "mod-disable-meshes",
        help="nonaktifkan seluruh mesh dengan mengosongkan index count",
    )
    mod_disable.add_argument("input", type=Path)
    mod_disable.add_argument("output", type=Path)
    mod_disable.add_argument("--force", action="store_true")
    mod_disable.set_defaults(run=_cmd_mod_disable_meshes)

    mod_patch = commands.add_parser(
        "mod-patch-vertices",
        help="tulis posisi hasil Blender ke MOD; topology dan jumlah vertex harus tetap",
    )
    mod_patch.add_argument("input", type=Path)
    mod_patch.add_argument("positions", type=Path)
    mod_patch.add_argument("output", type=Path)
    mod_patch.add_argument("--force", action="store_true")
    mod_patch.set_defaults(run=_cmd_mod_patch)

    map_template = commands.add_parser(
        "retarget-map-template",
        help="buat template mapping manual antara tulang sumber dan target",
    )
    map_template.add_argument("input", type=Path)
    map_template.add_argument("output", type=Path)
    map_template.add_argument("--force", action="store_true")
    map_template.set_defaults(run=_cmd_retarget_map_template)

    retarget_json = commands.add_parser(
        "mod-retarget-json",
        help="retarget skeleton/weight model sumber ke MOD template",
    )
    retarget_json.add_argument("input", type=Path)
    retarget_json.add_argument("output", type=Path)
    retarget_json.add_argument(
        "--bone-mode", choices=("auto-root", "manual"), default="auto-root"
    )
    retarget_json.add_argument("--bone-map", type=Path)
    retarget_json.add_argument(
        "--scale-mode",
        choices=("fit-template", "fit-bounds", "factor"),
        default="fit-template",
    )
    retarget_json.add_argument("--scale-factor", type=float, default=1.0)
    retarget_json.add_argument("--force", action="store_true")
    retarget_json.set_defaults(run=_cmd_mod_retarget_json)

    mod_build = commands.add_parser(
        "mod-build-from-json",
        help="buat MOD dengan topology baru dari JSON retarget one-weight",
    )
    mod_build.add_argument("input", type=Path)
    mod_build.add_argument("output", type=Path)
    mod_build.add_argument("--material-index", type=int)
    mod_build.add_argument("--mrl-template", type=Path)
    mod_build.add_argument("--mrl-output", type=Path)
    mod_build.add_argument("--archive-mrl-path")
    mod_build.add_argument("--archive-texture-prefix")
    mod_build.add_argument("--assets-manifest", type=Path)
    mod_build.add_argument(
        "--no-flip-v",
        action="store_true",
        help="jangan balik V UV saat menulis MOD (hanya untuk eksperimen)",
    )
    mod_build.add_argument(
        "--mask-mode",
        choices=("auto", "neutral", "keep"),
        default="auto",
        help="slot A (BM+A): auto=gambar <base>_s atau --mask-image, jika tidak ada isi datar; "
        "neutral=selalu datar; keep=biarkan seperti template",
    )
    mod_build.add_argument(
        "--mask-image",
        action="append",
        metavar="MATERIAL=GAMBAR",
        help="gambar mask untuk satu material sumber; dapat diulang",
    )
    mod_build.add_argument(
        "--material-class",
        action="append",
        metavar="MATERIAL=opaque|alpha|blend",
        help="paksa kelas render satu material sumber; dapat diulang",
    )
    mod_build.add_argument(
        "--aura-mesh",
        action="append",
        metavar="MESH_NAME",
        help="tambahkan overlay charge aura pada mesh sumber terpilih; dapat diulang",
    )
    mod_build.add_argument(
        "--aura-mesh-offset",
        action="append",
        metavar="MESH_NAME=OFFSET",
        help="atur offset mesh aura (0.25-3.0, langkah 0.25); dapat diulang",
    )
    mod_build.add_argument(
        "--material-selection",
        choices=("state", "sequential"),
        default="state",
        help="state=cocokkan kelas blend/opaque material template; "
        "sequential=berurutan dari material basis (perilaku lama)",
    )
    mod_build.add_argument(
        "--texture-binding",
        choices=("append", "reuse"),
        default="append",
        help="append menambah TEX dan memakai slot albedo MRL asli yang aman (1-3); "
        "reuse mengganti payload path TEX bawaan dan mengalihkan selector albedo "
        "ke slot bawaan aman bila perlu",
    )
    mod_build.add_argument(
        "--mod-texture-count",
        type=int,
        help="nilai header texture_count MOD; default memakai nilai template",
    )
    mod_build.add_argument(
        "--texture-compression",
        choices=("template", "auto", "bc1", "bc3"),
        default="template",
        help="kompresi albedo; auto memilih BC1 untuk opaque dan BC3 untuk alpha",
    )
    mod_build.add_argument(
        "--texture-max-size",
        type=int,
        help="batasi sisi terpanjang albedo sebelum encode; tidak melakukan upscale",
    )
    mod_build.add_argument("--force", action="store_true")
    mod_build.set_defaults(run=_cmd_mod_build_from_json)
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        args.run(args)
    except (OSError, ValueError, KeyError, TypeError, struct.error, zlib.error, json.JSONDecodeError) as error:
        parser.error(str(error))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
