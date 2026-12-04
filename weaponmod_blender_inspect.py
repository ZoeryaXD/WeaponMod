#!/usr/bin/env python3
"""Build a Blender scene for inspecting an original MHGU MOD and its skeleton."""

import argparse
import json
from math import radians
from pathlib import Path
import sys

import bpy
from mathutils import Matrix, Quaternion, Vector


def _arguments():
    extra = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    parser = argparse.ArgumentParser()
    parser.add_argument("--input-json", type=Path, required=True)
    parser.add_argument("--output-blend", type=Path, required=True)
    return parser.parse_args(extra)


def _clear_scene():
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)
    for datablocks in (bpy.data.meshes, bpy.data.materials, bpy.data.armatures):
        for datablock in list(datablocks):
            if datablock.users == 0:
                datablocks.remove(datablock)


def _mesh_material(index, binding, image_cache):
    colors = (
        (0.18, 0.52, 0.9, 1.0),
        (0.95, 0.4, 0.16, 1.0),
        (0.25, 0.75, 0.42, 1.0),
        (0.82, 0.68, 0.18, 1.0),
        (0.68, 0.38, 0.82, 1.0),
    )
    material_name = str(binding.get("name", "")).strip()
    name = f"Original_Material_{index:03d}"
    if material_name:
        name += f"_{material_name}"
    material = bpy.data.materials.new(name=name)
    material.diffuse_color = colors[index % len(colors)]
    texture_path = binding.get("texture")
    if texture_path:
        texture_file = Path(str(texture_path))
        if not texture_file.is_file():
            raise FileNotFoundError(f"Tekstur inspector tidak ditemukan: {texture_file}")
        image = image_cache.get(str(texture_file))
        if image is None:
            image = bpy.data.images.load(str(texture_file), check_existing=True)
            image.pack()
            image_cache[str(texture_file)] = image
        nodes = material.node_tree.nodes
        shader = next(
            (node for node in nodes if node.type == "BSDF_PRINCIPLED"),
            None,
        )
        if shader is None:
            raise ValueError(f"Material inspector tidak memiliki Principled BSDF: {name}")
        texture = nodes.new("ShaderNodeTexImage")
        texture.image = image
        texture.extension = "REPEAT"
        nodes.active = texture
        material.node_tree.links.new(
            texture.outputs["Color"],
            shader.inputs["Base Color"],
        )
        material.diffuse_color = (1.0, 1.0, 1.0, 1.0)
    material["original_mod_material"] = material_name
    material["original_mrl_material_index"] = binding.get("mrl_material_index", -1)
    material["original_albedo_slot"] = binding.get("albedo_slot", 0)
    return material


def _create_mesh(mesh_data, collection, material_bindings, materials, image_cache):
    name = str(mesh_data.get("name", "OriginalMesh"))
    vertices = mesh_data.get("positions")
    triangles = mesh_data.get("triangles")
    if not isinstance(vertices, list) or not isinstance(triangles, list):
        raise ValueError(f"Mesh preview tidak valid: {name}")
    uvs = mesh_data.get("uvs")
    if uvs is not None and (
        not isinstance(uvs, list)
        or len(uvs) != len(vertices)
        or any(not isinstance(uv, list) or len(uv) != 2 for uv in uvs)
    ):
        raise ValueError(f"UV mesh preview tidak valid: {name}")
    normals = mesh_data.get("normals")
    if normals is not None and (
        not isinstance(normals, list)
        or len(normals) != len(vertices)
        or any(not isinstance(normal, list) or len(normal) != 3 for normal in normals)
    ):
        raise ValueError(f"Normal mesh preview tidak valid: {name}")

    mesh = bpy.data.meshes.new(name + "_Mesh")
    mesh.from_pydata(vertices, [], triangles)
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    collection.objects.link(obj)
    material_index = int(mesh_data.get("material", 0))
    material_key = (material_index, uvs is not None)
    material = materials.get(material_key)
    if material is None:
        binding = dict(material_bindings.get(material_index, {}))
        if uvs is None:
            binding.pop("texture", None)
        material = _mesh_material(material_index, binding, image_cache)
        materials[material_key] = material
    mesh.materials.append(material)
    obj["mod_material_index"] = material_index
    if uvs is not None:
        uv_layer = mesh.uv_layers.new(name="UVMap")
        for loop in mesh.loops:
            uv_layer.data[loop.index].uv = uvs[loop.vertex_index]
    for polygon in mesh.polygons:
        polygon.use_smooth = normals is not None
    if normals is not None:
        mesh.normals_split_custom_set_from_vertices(normals)
    return obj, vertices


def _create_armature(bones, matrices, collection, model_extent):
    if not isinstance(bones, list) or not isinstance(matrices, list):
        raise ValueError("Inspector tidak memiliki daftar bone dan matriks.")
    if not bones or len(bones) != len(matrices):
        raise ValueError("Jumlah bone dan matriks skeleton tidak cocok.")
    world_matrices = [Matrix(matrix) for matrix in matrices]
    heads = [matrix.translation.copy() for matrix in world_matrices]
    children = [[] for _ in bones]
    for index, bone in enumerate(bones):
        parent = bone.get("parent")
        if parent is None:
            continue
        if isinstance(parent, bool) or not isinstance(parent, int) or not 0 <= parent < len(bones):
            raise ValueError(f"Parent bone di luar rentang: {parent}")
        children[parent].append(index)

    armature_data = bpy.data.armatures.new("Original_MOD_Skeleton")
    armature_data.display_type = "STICK"
    armature_data.show_names = True
    armature = bpy.data.objects.new("WM_OriginalSkeleton", armature_data)
    collection.objects.link(armature)
    armature.show_in_front = True

    bpy.context.view_layer.objects.active = armature
    armature.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    edit_bones = []
    fallback_length = max(model_extent * 0.08, 0.01)
    for index, bone_data in enumerate(bones):
        bone_id = bone_data.get("id", index)
        bone = armature_data.edit_bones.new(f"Bone_{index:03d}_ID{bone_id}")
        bone.head = heads[index]
        child_positions = [heads[child] for child in children[index]]
        if child_positions:
            tail = max(child_positions, key=lambda point: (point - heads[index]).length)
        else:
            direction = world_matrices[index].to_3x3() @ Vector((0.0, 1.0, 0.0))
            if direction.length < 1e-8:
                direction = Vector((0.0, 0.0, 1.0))
            tail = heads[index] + direction.normalized() * fallback_length
        if (tail - heads[index]).length < 1e-8:
            tail = heads[index] + Vector((0.0, fallback_length, 0.0))
        bone.tail = tail
        edit_bones.append(bone)

    for index, bone_data in enumerate(bones):
        parent = bone_data.get("parent")
        if parent is not None:
            edit_bones[index].parent = edit_bones[parent]
    bpy.ops.object.mode_set(mode="OBJECT")
    armature.select_set(False)
    return heads


def _configure_view(center, extent):
    view_rotation = Vector((4.0, -3.0, 6.0)).to_track_quat("Z", "Y")
    view_rotation = view_rotation @ Quaternion((0.0, 0.0, 1.0), radians(35.0))
    for screen in bpy.data.screens:
        for area in screen.areas:
            if area.type != "VIEW_3D":
                continue
            space = area.spaces.active
            space.region_3d.view_location = center
            space.region_3d.view_distance = max(extent * 2.4, 0.1)
            space.region_3d.view_rotation = view_rotation
            space.region_3d.view_perspective = "PERSP"
            space.shading.type = "SOLID"
            space.shading.color_type = "TEXTURE"


def create_inspector(args):
    payload = json.loads(args.input_json.read_text(encoding="utf-8"))
    if payload.get("schema_version") != 1:
        raise ValueError("Inspector JSON harus menggunakan schema_version 1.")
    bones = payload.get("bones")
    matrices = payload.get("world_matrices")
    meshes = payload.get("meshes")
    raw_bindings = payload.get("material_bindings", [])
    if not isinstance(meshes, list) or not meshes:
        raise ValueError("Inspector tidak memiliki mesh.")
    if not isinstance(raw_bindings, list):
        raise ValueError("Daftar material inspector tidak valid.")

    material_bindings = {}
    for binding in raw_bindings:
        if not isinstance(binding, dict):
            raise ValueError("Record material inspector tidak valid.")
        index = binding.get("material_index")
        if isinstance(index, bool) or not isinstance(index, int) or index < 0:
            raise ValueError("Index material inspector tidak valid.")
        material_bindings[index] = binding

    _clear_scene()
    scene = bpy.context.scene
    collection = bpy.data.collections.new("WeaponMod - Original MOD")
    scene.collection.children.link(collection)
    all_positions = []
    materials = {}
    image_cache = {}
    for mesh_data in meshes:
        _, vertices = _create_mesh(
            mesh_data,
            collection,
            material_bindings,
            materials,
            image_cache,
        )
        all_positions.extend(Vector(point) for point in vertices)
    if not all_positions:
        raise ValueError("MOD tidak memiliki vertex untuk ditampilkan.")

    minimum = Vector((
        min(point.x for point in all_positions),
        min(point.y for point in all_positions),
        min(point.z for point in all_positions),
    ))
    maximum = Vector((
        max(point.x for point in all_positions),
        max(point.y for point in all_positions),
        max(point.z for point in all_positions),
    ))
    center = (minimum + maximum) * 0.5
    extent = max((maximum - minimum).length, 0.1)
    _create_armature(bones, matrices, collection, extent)
    _configure_view(center, extent)

    scene["weaponmod_source_mod"] = str(payload.get("template", ""))
    scene["weaponmod_bone_count"] = len(bones)
    scene["weaponmod_mesh_count"] = len(meshes)
    args.output_blend.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.wm.save_as_mainfile(filepath=str(args.output_blend), relative_remap=False)
    print(f"Inspector MOD siap: {args.output_blend}")


if __name__ == "__main__":
    create_inspector(_arguments())
