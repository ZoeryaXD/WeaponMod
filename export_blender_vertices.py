"""Export imported MHGU Blender mesh vertex coordinates for weaponmod_converter.py."""

import argparse
import json
from pathlib import Path
import re
import sys

import bpy


def _arguments():
    extra = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path)
    return parser.parse_args(extra)


def main():
    args = _arguments()
    if not bpy.data.filepath:
        raise RuntimeError("Simpan file .blend terlebih dahulu.")
    meshes = {}
    for obj in bpy.data.objects:
        if not re.fullmatch(r"Mesh_\d{3}", obj.name):
            continue
        if obj.type != "MESH":
            raise RuntimeError(f"{obj.name} bukan objek mesh.")
        if any(abs(float(value) - expected) > 1e-6
               for value, expected in zip(obj.location, (0.0, 0.0, 0.0))):
            raise RuntimeError(f"{obj.name}: ubah vertex di Edit Mode, bukan transform objek.")
        if any(abs(float(value) - expected) > 1e-6
               for value, expected in zip(obj.rotation_euler, (0.0, 0.0, 0.0))):
            raise RuntimeError(f"{obj.name}: reset rotasi objek sebelum export.")
        if any(abs(float(value) - expected) > 1e-6
               for value, expected in zip(obj.scale, (1.0, 1.0, 1.0))):
            raise RuntimeError(f"{obj.name}: reset scale objek sebelum export.")
        unsupported = [modifier.name for modifier in obj.modifiers if modifier.type != "ARMATURE"]
        if unsupported:
            raise RuntimeError(f"{obj.name}: modifier selain Armature tidak didukung: {unsupported}")
        meshes[obj.name] = [[float(v.co.x), float(v.co.y), float(v.co.z)] for v in obj.data.vertices]
    if not meshes:
        raise RuntimeError("Tidak ditemukan objek Mesh_NNN dari MHGU Blender Importer.")

    output = args.output or Path(bpy.data.filepath).with_name(
        Path(bpy.data.filepath).stem + "_vertices.json"
    )
    payload = {
        "schema_version": 1,
        "coordinate_space": "blender_local_x90",
        "source_blend": str(Path(bpy.data.filepath)),
        "meshes": dict(sorted(meshes.items())),
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    print(f"{len(meshes)} mesh diekspor ke {output}")


if __name__ == "__main__":
    main()
