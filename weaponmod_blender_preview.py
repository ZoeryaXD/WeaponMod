#!/usr/bin/env python3
"""Create an interactive Blender comparison scene for an MHGU weapon replacement."""

import argparse
import copy
import hashlib
import json
from pathlib import Path
import sys

import bpy
from mathutils import Matrix, Vector


def _arguments():
    extra = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    parser = argparse.ArgumentParser()
    parser.add_argument("--reference-json", type=Path, required=True)
    parser.add_argument("--input-json", type=Path, required=True)
    parser.add_argument("--source-json", type=Path, required=True)
    parser.add_argument("--output-blend", type=Path, required=True)
    parser.add_argument("--adjusted-json", type=Path, required=True)
    parser.add_argument(
        "--layout",
        choices=("overlay", "side_by_side"),
        default="overlay",
    )
    return parser.parse_args(extra)


def _read_json(path, coordinate_space):
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("schema_version") != 1 or payload.get("coordinate_space") != coordinate_space:
        raise ValueError(f"Format JSON tidak sesuai: {path}")
    return payload


def _clear_scene():
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)
    for datablocks in (bpy.data.meshes, bpy.data.materials, bpy.data.images):
        for datablock in list(datablocks):
            if datablock.users == 0:
                datablocks.remove(datablock)


def _make_material(name, color, image_path=None):
    material = bpy.data.materials.new(name=name)
    material.diffuse_color = color
    material.use_nodes = True
    nodes = material.node_tree.nodes
    shader = next((node for node in nodes if node.type == "BSDF_PRINCIPLED"), None)
    if shader is None:
        raise RuntimeError(f"Material Blender tidak memiliki Principled BSDF: {name}")
    shader.inputs["Base Color"].default_value = color
    shader.inputs["Roughness"].default_value = 0.55
    if image_path:
        image_file = Path(image_path)
        if not image_file.is_file():
            raise FileNotFoundError(f"Gambar material preview tidak ditemukan: {image_file}")
        image = bpy.data.images.load(str(image_file), check_existing=True)
        if image.packed_file is None:
            image.pack()
        texture = nodes.new("ShaderNodeTexImage")
        texture.image = image
        material.node_tree.links.new(texture.outputs["Color"], shader.inputs["Base Color"])
        if "Alpha" in shader.inputs:
            material.node_tree.links.new(texture.outputs["Alpha"], shader.inputs["Alpha"])
    return material


def _create_mesh_object(name, mesh_data, collection, material=None, wire=False):
    vertices = mesh_data.get("positions")
    faces = mesh_data.get("triangles")
    if not isinstance(vertices, list) or not isinstance(faces, list):
        raise ValueError(f"Geometri preview tidak valid: {name}")
    mesh = bpy.data.meshes.new(name + "_Mesh")
    mesh.from_pydata(vertices, [], faces)
    mesh.update()
    uv_values = mesh_data.get("uv")
    if isinstance(uv_values, list) and len(uv_values) == len(vertices):
        uv_layer = mesh.uv_layers.new(name="WeaponModUV")
        for loop in mesh.loops:
            uv_layer.data[loop.index].uv = uv_values[loop.vertex_index]
    obj = bpy.data.objects.new(name, mesh)
    collection.objects.link(obj)
    if material is not None:
        mesh.materials.append(material)
    for polygon in mesh.polygons:
        polygon.use_smooth = True
    if wire:
        obj.display_type = "WIRE"
        obj.show_in_front = True
        obj.color = (0.18, 0.55, 1.0, 1.0)
    return obj


def _replacement_materials(mesh_data, cache):
    names = mesh_data.get("materials")
    textures = mesh_data.get("material_textures")
    if not isinstance(names, list) or not names:
        names = ["Replacement"]
    if not isinstance(textures, list) or len(textures) != len(names):
        textures = [None] * len(names)
    result = []
    for index, name_value in enumerate(names):
        name = str(name_value or f"Material_{index:03d}")
        image_path = textures[index]
        key = (name, str(image_path or "").casefold())
        if key not in cache:
            cache[key] = _make_material(
                "WM_New_" + name,
                (0.75, 0.5, 0.16, 1.0),
                str(image_path) if image_path else None,
            )
        result.append(cache[key])
    return result


def _create_replacement_mesh(mesh_data, collection, root, material_cache):
    name = str(mesh_data.get("name", "Replacement"))
    obj = _create_mesh_object(name, mesh_data, collection)
    obj.parent = root
    obj.matrix_parent_inverse = Matrix.Identity(4)
    materials = _replacement_materials(mesh_data, material_cache)
    for material in materials:
        obj.data.materials.append(material)
    triangle_materials = mesh_data.get("triangle_materials")
    if triangle_materials is not None:
        if len(triangle_materials) != len(obj.data.polygons):
            raise ValueError(f"{name}: daftar material per triangle tidak cocok.")
        for polygon, material_index in zip(obj.data.polygons, triangle_materials):
            if isinstance(material_index, bool) or not isinstance(material_index, int):
                raise ValueError(f"{name}: indeks material triangle tidak valid.")
            if not 0 <= material_index < len(materials):
                raise ValueError(f"{name}: indeks material triangle di luar rentang.")
            polygon.material_index = material_index
    return obj


def _scene_layout_update(scene, _context):
    reference_root = bpy.data.objects.get("WM_OriginalReference")
    if reference_root is None:
        return
    offset = float(scene.get("weaponmod_reference_offset", 1.0))
    reference_root.location.x = -offset if scene.weaponmod_preview_layout == "side_by_side" else 0.0


def _export_adjusted_json(context):
    scene = context.scene
    source_path = Path(scene["weaponmod_source_json"])
    input_path = Path(scene["weaponmod_input_json"])
    output_path = Path(scene["weaponmod_adjusted_json"])
    payload = copy.deepcopy(_read_json(input_path, "target_blender_rest"))
    replacement_root = bpy.data.objects.get("WM_ReplacementRoot")
    if replacement_root is None:
        raise RuntimeError("Objek WM_ReplacementRoot tidak ditemukan.")
    context.view_layer.update()
    matrix = replacement_root.matrix_world.copy()
    initial_values = replacement_root.get("weaponmod_initial_matrix")
    if initial_values is not None and len(initial_values) == 16:
        initial_matrix = Matrix(tuple(
            tuple(float(initial_values[row * 4 + column]) for column in range(4))
            for row in range(4)
        ))
    else:
        initial_matrix = Matrix.Identity(4)
    adjustment_matrix = matrix @ initial_matrix.inverted()
    normal_matrix = adjustment_matrix.to_3x3().inverted().transposed()
    for mesh in payload["meshes"]:
        positions = []
        for point in mesh["positions"]:
            value = adjustment_matrix @ Vector(
                (float(point[0]), float(point[1]), float(point[2]), 1.0)
            )
            positions.append([float(value.x), float(value.y), float(value.z)])
        mesh["positions"] = positions
        normals = mesh.get("normals")
        if isinstance(normals, list):
            mesh["normals"] = [
                list((normal_matrix @ Vector(normal)).normalized())
                for normal in normals
            ]
    payload["blender_preview"] = {
        "source_retargeted_json": str(source_path.resolve()),
        "source_sha256": scene["weaponmod_source_sha256"],
        "input_json": str(input_path.resolve()),
        "root_matrix": [
            [float(value) for value in row]
            for row in matrix
        ],
        "adjustment_matrix": [
            [float(value) for value in row]
            for row in adjustment_matrix
        ],
        "layout": scene.weaponmod_preview_layout,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    return output_path


class WEAPONMOD_OT_export_adjustment(bpy.types.Operator):
    bl_idname = "weaponmod.export_adjustment"
    bl_label = "Ekspor Posisi ke Proyek"
    bl_description = "Simpan posisi, rotasi, dan skala model pengganti untuk build MOD"

    def execute(self, context):
        try:
            output_path = _export_adjusted_json(context)
        except (OSError, ValueError, KeyError, TypeError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        self.report({"INFO"}, f"Penyesuaian disimpan: {output_path}")
        return {"FINISHED"}


class WEAPONMOD_PT_preview(bpy.types.Panel):
    bl_label = "WeaponMod Preview"
    bl_idname = "WEAPONMOD_PT_preview"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "WeaponMod"

    def draw(self, context):
        layout = self.layout
        layout.prop(context.scene, "weaponmod_preview_layout", expand=True)
        layout.label(text="Pilih WM_ReplacementRoot, lalu gunakan G/R/S.")
        missing_count = int(context.scene.get("weaponmod_missing_base_color_count", 0))
        if missing_count:
            layout.label(
                text=f"{missing_count} material tidak memiliki gambar Base Color.",
                icon="INFO",
            )
        layout.operator(WEAPONMOD_OT_export_adjustment.bl_idname, icon="EXPORT")


def _register_preview_ui(
    layout,
    source_json,
    input_json,
    adjusted_json,
    reference_width,
    missing_base_color_count,
):
    scene = bpy.context.scene
    scene["weaponmod_source_json"] = str(source_json.resolve())
    scene["weaponmod_source_sha256"] = hashlib.sha256(source_json.read_bytes()).hexdigest()
    scene["weaponmod_input_json"] = str(input_json.resolve())
    scene["weaponmod_adjusted_json"] = str(adjusted_json.resolve())
    scene["weaponmod_reference_offset"] = max(reference_width * 1.4, 1.0)
    scene["weaponmod_missing_base_color_count"] = int(missing_base_color_count)
    if not hasattr(bpy.types.Scene, "weaponmod_preview_layout"):
        bpy.types.Scene.weaponmod_preview_layout = bpy.props.EnumProperty(
            name="Layout",
            items=(
                ("overlay", "Overlay", "Tumpuk model untuk menyelaraskan posisi"),
                ("side_by_side", "Berdampingan", "Geser model asli ke kiri"),
            ),
            default=layout,
            update=_scene_layout_update,
        )
    else:
        scene.weaponmod_preview_layout = layout
    bpy.utils.register_class(WEAPONMOD_OT_export_adjustment)
    bpy.utils.register_class(WEAPONMOD_PT_preview)
    _scene_layout_update(scene, bpy.context)


def _configure_view(reference_meshes, replacement_meshes):
    points = [
        Vector(point)
        for mesh in reference_meshes + replacement_meshes
        for point in mesh.get("positions", [])
    ]
    if points:
        minimum = Vector((min(point[i] for point in points) for i in range(3)))
        maximum = Vector((max(point[i] for point in points) for i in range(3)))
        center = (minimum + maximum) * 0.5
        extent = max((maximum - minimum).length, 0.001)
    else:
        center, extent = Vector((0, 0, 0)), 1.0
    for screen in bpy.data.screens:
        for area in screen.areas:
            if area.type != "VIEW_3D":
                continue
            space = area.spaces.active
            space.region_3d.view_location = center
            space.region_3d.view_distance = max(extent * 2.4, 0.05)
            space.shading.type = "SOLID"
            space.shading.color_type = "TEXTURE"


def create_preview(args):
    reference = _read_json(args.reference_json, "target_blender_rest")
    replacement = _read_json(args.input_json, "target_blender_rest")
    source_payload = _read_json(args.source_json, "target_blender_rest")
    if Path(str(replacement.get("template", ""))).resolve() != Path(
        str(source_payload.get("template", ""))
    ).resolve():
        raise ValueError("JSON preview dibuat dengan MOD template yang berbeda.")
    if Path(str(reference.get("template", ""))).resolve() != Path(
        str(source_payload.get("template", ""))
    ).resolve():
        raise ValueError("Geometri referensi tidak cocok dengan MOD template.")

    _clear_scene()
    scene = bpy.context.scene
    reference_collection = bpy.data.collections.new("WeaponMod - Model Asli")
    replacement_collection = bpy.data.collections.new("WeaponMod - Model Pengganti")
    scene.collection.children.link(reference_collection)
    scene.collection.children.link(replacement_collection)

    reference_root = bpy.data.objects.new("WM_OriginalReference", None)
    reference_collection.objects.link(reference_root)
    reference_root.empty_display_type = "PLAIN_AXES"
    reference_root.empty_display_size = 0.15
    reference_materials = {}
    reference_colors = (
        (0.15, 0.5, 1.0, 1.0),
        (1.0, 0.35, 0.12, 1.0),
        (0.2, 0.9, 0.35, 1.0),
        (0.95, 0.8, 0.12, 1.0),
    )
    reference_width_points = []
    for mesh_data in reference.get("meshes", []):
        material_index = int(mesh_data.get("material", 0))
        if material_index not in reference_materials:
            color = reference_colors[material_index % len(reference_colors)]
            reference_materials[material_index] = _make_material(
                f"WM_Original_Material_{material_index:02d}", color
            )
        obj = _create_mesh_object(
            str(mesh_data.get("name", "Original")),
            mesh_data,
            reference_collection,
            reference_materials[material_index],
            wire=True,
        )
        obj.parent = reference_root
        obj.matrix_parent_inverse = Matrix.Identity(4)
        reference_width_points.extend(mesh_data.get("positions", []))

    replacement_root = bpy.data.objects.new("WM_ReplacementRoot", None)
    replacement_collection.objects.link(replacement_root)
    replacement_root.empty_display_type = "SPHERE"
    replacement_root.empty_display_size = 0.08
    replacement_root.show_in_front = True
    replacement_points = [
        Vector(point)
        for mesh_data in replacement.get("meshes", [])
        for point in mesh_data.get("positions", [])
    ]
    if replacement_points:
        minimum = Vector(min(point[axis] for point in replacement_points) for axis in range(3))
        maximum = Vector(max(point[axis] for point in replacement_points) for axis in range(3))
        replacement_center = (minimum + maximum) * 0.5
    else:
        replacement_center = Vector((0.0, 0.0, 0.0))
    replacement_root.location = replacement_center
    bpy.context.view_layer.update()
    replacement_root["weaponmod_initial_matrix"] = [
        float(value)
        for row in replacement_root.matrix_world
        for value in row
    ]

    material_cache = {}
    missing_base_color_count = 0
    for mesh_data in replacement.get("meshes", []):
        local_mesh_data = dict(mesh_data)
        local_mesh_data["positions"] = [
            [
                float(point[axis]) - replacement_center[axis]
                for axis in range(3)
            ]
            for point in mesh_data.get("positions", [])
        ]
        textures = mesh_data.get("material_textures")
        if isinstance(textures, list):
            missing_base_color_count += sum(1 for texture in textures if not texture)
        else:
            missing_base_color_count += len(mesh_data.get("materials", []))
        _create_replacement_mesh(
            local_mesh_data,
            replacement_collection,
            replacement_root,
            material_cache,
        )

    if reference_width_points:
        x_values = [float(point[0]) for point in reference_width_points]
        reference_width = max(x_values) - min(x_values)
    else:
        reference_width = 1.0
    _register_preview_ui(
        args.layout,
        args.source_json,
        args.input_json,
        args.adjusted_json,
        reference_width,
        missing_base_color_count,
    )
    bpy.ops.object.select_all(action="DESELECT")
    replacement_root.select_set(True)
    bpy.context.view_layer.objects.active = replacement_root
    _configure_view(reference.get("meshes", []), replacement.get("meshes", []))
    args.output_blend.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.wm.save_as_mainfile(
        filepath=str(args.output_blend),
        relative_remap=False,
    )
    print(f"Preview Blender siap: {args.output_blend}")


if __name__ == "__main__":
    create_preview(_arguments())
