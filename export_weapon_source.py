#!/usr/bin/env python3
"""Import supported 3D models in Blender and export source rig/mesh data for WeaponMod."""

import argparse
import json
import math
import re
from pathlib import Path
import struct
import sys

import bpy


MOD_HEADER_SIZE = 0x40
MOD_BONE_RECORD_SIZE = 24
MOD_MAGIC = b"MOD\0"
MMD_NON_BONE_VERTEX_GROUPS = frozenset({"mmd_edge_scale", "mmd_vertex_order"})


class MmdToolsUnavailableError(RuntimeError):
    pass


def _arguments():
    extra = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--template", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--force", action="store_true")
    return parser.parse_args(extra)


def _matrix_rows(matrix):
    return [[float(value) for value in row] for row in matrix]


def _read_target_skeleton(path):
    data = path.read_bytes()
    if len(data) < MOD_HEADER_SIZE:
        raise ValueError("Header MOD template terpotong.")
    magic, version, bone_count = struct.unpack_from("<4shH", data, 0)
    if magic != MOD_MAGIC or (version & 0xFFFF) != 0xD4:
        raise ValueError("Template harus MOD MHGU v0xD4.")
    offsets = struct.unpack_from("<10I", data, 0x18)
    bones_offset = offsets[3]
    local_offset = bones_offset + bone_count * MOD_BONE_RECORD_SIZE
    absolute_offset = local_offset + bone_count * 64
    if absolute_offset + bone_count * 64 > len(data):
        raise ValueError("Tabel skeleton pada MOD template terpotong.")

    bones = []
    for index in range(bone_count):
        record_offset = bones_offset + index * MOD_BONE_RECORD_SIZE
        record = data[record_offset:record_offset + MOD_BONE_RECORD_SIZE]
        local = struct.unpack_from("<16f", data, local_offset + index * 64)
        absolute = struct.unpack_from("<16f", data, absolute_offset + index * 64)
        bones.append({
            "index": index,
            "id": record[0],
            "parent": None if record[1] == 0xFF else record[1],
            "record_hex": record.hex(),
            "local_matrix": list(local),
            "absolute_matrix": list(absolute),
        })
    return {
        "version": version & 0xFFFF,
        "bone_count": bone_count,
        "bones": bones,
    }


def _import_source(source):
    extension = source.suffix.lower()
    if extension == ".fbx":
        bpy.ops.import_scene.fbx(filepath=str(source), use_anim=False)
    elif extension == ".pmx":
        try:
            import_operator = bpy.ops.mmd_tools.import_model
            import_operator.get_rna_type()
        except (AttributeError, KeyError, RuntimeError) as error:
            raise MmdToolsUnavailableError(
                "PMX tidak dapat diimpor karena addon MMD Tools belum terpasang "
                "atau belum aktif pada Blender yang dipilih. Pasang dan aktifkan "
                "MMD Tools, lalu jalankan impor kembali."
            ) from error
        import_operator(filepath=str(source))
    elif extension in (".glb", ".gltf"):
        bpy.ops.import_scene.gltf(filepath=str(source))
    elif extension == ".obj":
        if hasattr(bpy.ops.wm, "obj_import"):
            bpy.ops.wm.obj_import(filepath=str(source))
        else:
            bpy.ops.import_scene.obj(filepath=str(source))
    elif extension == ".dae":
        bpy.ops.wm.collada_import(filepath=str(source))
    elif extension == ".stl":
        bpy.ops.wm.stl_import(filepath=str(source))
    elif extension == ".ply":
        bpy.ops.wm.ply_import(filepath=str(source))
    elif extension == ".blend":
        with bpy.data.libraries.load(str(source), link=False) as (source_data, target_data):
            target_data.objects = list(source_data.objects)
        for obj in target_data.objects:
            if obj is not None:
                bpy.context.scene.collection.objects.link(obj)
    else:
        raise ValueError(
            "Format sumber harus FBX, PMX, BLEND, GLB/GLTF, OBJ, DAE, STL, atau PLY."
        )


def _materialize_image_files(meshes, output, source):
    _link_package_base_color_images(meshes, source)
    texture_directory = output.parent / (output.stem + "_textures")
    saved_images = {}
    for obj in meshes:
        for slot in obj.material_slots:
            material = slot.material
            if material is None or not material.use_nodes or material.node_tree is None:
                continue
            for node in material.node_tree.nodes:
                image = getattr(node, "image", None)
                if image is None or image.source != "FILE":
                    continue
                image_path = Path(bpy.path.abspath(image.filepath))
                if (
                    not image_path.is_file()
                    and source.suffix.lower() == ".blend"
                    and image.filepath.startswith("//")
                ):
                    image_path = source.parent / image.filepath[2:]
                    if image_path.is_file():
                        image.filepath = str(image_path.resolve())
                if not image.packed_file and image_path.is_file():
                    continue
                if image.name in saved_images:
                    continue
                texture_directory.mkdir(parents=True, exist_ok=True)
                base_name = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(image.name).stem)
                image.file_format = "PNG"
                image.filepath_raw = str(texture_directory / f"{base_name or 'texture'}.png")
                image.save()
                saved_path = Path(image.filepath_raw)
                if not saved_path.is_file():
                    raise OSError(f"Gambar material tidak berhasil disimpan: {saved_path}")
                saved_images[image.name] = saved_path


def _bind_static_meshes(meshes, rig):
    root_bone = next((bone for bone in rig.data.bones if bone.parent is None), None)
    if root_bone is None:
        raise ValueError(f"Armature {rig.name} tidak memiliki bone root.")
    for obj in meshes:
        if any(mod.type == "ARMATURE" and mod.object == rig for mod in obj.modifiers):
            continue
        group = obj.vertex_groups.get(root_bone.name)
        if group is None:
            group = obj.vertex_groups.new(name=root_bone.name)
        if len(obj.data.vertices):
            group.add(list(range(len(obj.data.vertices))), 1.0, "REPLACE")
        modifier = obj.modifiers.new(name="WeaponMod_RigidBind", type="ARMATURE")
        modifier.object = rig


def _create_static_rig(meshes):
    armature_data = bpy.data.armatures.new("WeaponMod_StaticRig")
    rig = bpy.data.objects.new("WeaponMod_StaticRig", armature_data)
    bpy.context.scene.collection.objects.link(rig)
    bpy.context.view_layer.objects.active = rig
    rig.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    bone = armature_data.edit_bones.new("root")
    bone.head = (0.0, 0.0, 0.0)
    bone.tail = (0.0, 0.0, 1.0)
    bpy.ops.object.mode_set(mode="OBJECT")
    for obj in meshes:
        group = obj.vertex_groups.new(name="root")
        if len(obj.data.vertices):
            group.add(list(range(len(obj.data.vertices))), 1.0, "REPLACE")
        modifier = obj.modifiers.new(name="WeaponMod_RigidBind", type="ARMATURE")
        modifier.object = rig
    return rig


def _primary_rig(meshes, rigs):
    scores = {
        rig: sum(
            len(mesh.data.vertices)
            for mesh in meshes
            if any(mod.type == "ARMATURE" and mod.object == rig for mod in mesh.modifiers)
        )
        for rig in rigs
    }
    rig = max(scores, key=scores.get)
    if scores[rig] == 0:
        raise ValueError("Tidak ditemukan mesh yang terhubung ke skeleton sumber.")
    return rig


def _base_color_texture_path(material):
    if material is None or not material.use_nodes or material.node_tree is None:
        return None
    shader_nodes = [
        node for node in material.node_tree.nodes
        if node.type == "BSDF_PRINCIPLED"
    ]
    image = None
    if len(shader_nodes) > 1:
        raise ValueError(f"{material.name}: material harus memiliki satu Principled BSDF.")
    if shader_nodes:
        base_color = shader_nodes[0].inputs.get("Base Color")
        if base_color is not None and base_color.is_linked:
            image_nodes = [
                link.from_node
                for link in base_color.links
                if link.from_node.type == "TEX_IMAGE"
            ]
            if len(image_nodes) != 1 or len(base_color.links) != 1:
                raise ValueError(
                    f"{material.name}: input Base Color harus terhubung langsung ke "
                    "satu Image Texture."
                )
            image = image_nodes[0].image

    if image is None:
        image_nodes = [
            node for node in material.node_tree.nodes
            if node.type == "TEX_IMAGE" and node.image is not None
            and node.image.source == "FILE"
        ]
        mmd_base_images = [
            node.image for node in image_nodes
            if node.name == "mmd_base_tex"
            or any(
                link.to_node.type == "GROUP"
                and link.to_socket.name in ("Base Tex", "Base Texture")
                for link in node.outputs["Color"].links
            )
        ]
        if len(mmd_base_images) > 1:
            raise ValueError(f"{material.name}: ditemukan lebih dari satu gambar MMD base texture.")
        if mmd_base_images:
            image = mmd_base_images[0]
    if image is None or image.source != "FILE":
        return None
    image_path = Path(bpy.path.abspath(image.filepath))
    if not image_path.is_file():
        raise FileNotFoundError(
            f"{material.name}: gambar Base Color tidak ditemukan: {image_path}"
        )
    return str(image_path.resolve())


def _texture_name_tokens(value):
    return {
        token
        for token in re.findall(r"[a-z0-9]+", Path(str(value)).stem.casefold())
        if token != "poly"
    }


def _source_package_texture_files(source):
    source = Path(source).resolve()
    package_root = (
        source.parent.parent
        if source.parent.name.casefold() == "source"
        else source.parent
    )
    texture_root = package_root / "textures"
    if not texture_root.is_dir():
        return []
    extensions = {".bmp", ".jpeg", ".jpg", ".png", ".tga", ".tif", ".tiff", ".webp"}
    return sorted(
        path for path in texture_root.rglob("*")
        if path.is_file() and path.suffix.casefold() in extensions
    )


def _resolve_package_image(image_name, package_images):
    expected_name = Path(str(image_name)).name.casefold()
    exact = [path for path in package_images if path.name.casefold() == expected_name]
    if len(exact) == 1:
        return exact[0]
    expected_tokens = _texture_name_tokens(image_name)
    if not expected_tokens:
        return None
    equivalent = [
        path for path in package_images
        if _texture_name_tokens(path.name) == expected_tokens
    ]
    return equivalent[0] if len(equivalent) == 1 else None


def _is_base_color_image(path):
    tokens = _texture_name_tokens(path.name)
    return bool(tokens.intersection({"albedo", "basecolor", "bc", "diffuse"}))


def _has_base_color_image_node(material):
    if not material.use_nodes or material.node_tree is None:
        return False
    shaders = [
        node for node in material.node_tree.nodes
        if node.type == "BSDF_PRINCIPLED"
    ]
    if len(shaders) != 1:
        return False
    base_color = shaders[0].inputs.get("Base Color")
    return base_color is not None and any(
        link.from_node.type == "TEX_IMAGE"
        and getattr(link.from_node, "image", None) is not None
        for link in base_color.links
    )


def _link_package_base_color_images(meshes, source):
    package_images = _source_package_texture_files(source)
    if not package_images:
        return

    materials = []
    for obj in meshes:
        for slot in obj.material_slots:
            if slot.material is not None and slot.material not in materials:
                materials.append(slot.material)

    for material in materials:
        if not material.use_nodes or material.node_tree is None:
            continue
        for node in material.node_tree.nodes:
            image = getattr(node, "image", None)
            if image is None or image.source != "FILE":
                continue
            image_path = Path(bpy.path.abspath(image.filepath))
            if image_path.is_file():
                continue
            resolved = _resolve_package_image(image.filepath or image.name, package_images)
            if resolved is not None:
                image.filepath = str(resolved.resolve())
                image.reload()

    package_base_images = [
        path for path in package_images if _is_base_color_image(path)
    ]
    for material in materials:
        if _has_base_color_image_node(material):
            continue
        if not material.use_nodes or material.node_tree is None:
            continue
        shaders = [
            node for node in material.node_tree.nodes
            if node.type == "BSDF_PRINCIPLED"
        ]
        if len(shaders) != 1:
            continue
        base_color = shaders[0].inputs.get("Base Color")
        if base_color is None or base_color.is_linked:
            continue
        material_tokens = _texture_name_tokens(material.name)
        matches = [
            path for path in package_base_images
            if material_tokens.intersection(_texture_name_tokens(path.name))
        ]
        if len(matches) != 1:
            continue
        image = bpy.data.images.load(str(matches[0]), check_existing=True)
        texture_node = material.node_tree.nodes.new("ShaderNodeTexImage")
        texture_node.image = image
        material.node_tree.links.new(texture_node.outputs["Color"], base_color)


def _mesh_data(obj, rig, bone_ids):
    mesh = obj.data
    mesh.calc_loop_triangles()
    uv_layer = mesh.uv_layers.active
    transform = obj.matrix_world
    normal_transform = transform.to_3x3().inverted().transposed()
    reverse_winding = transform.to_3x3().determinant() < 0
    group_bones = {
        group.index: bone_ids[group.name]
        for group in obj.vertex_groups
        if group.name in bone_ids
    }
    positions = []
    normals = []
    uvs = []
    weights = []
    triangles = []
    triangle_materials = []

    for triangle in mesh.loop_triangles:
        loop_indices = list(triangle.loops)
        if reverse_winding:
            loop_indices.reverse()
        face = []
        for loop_index in loop_indices:
            vertex_index = mesh.loops[loop_index].vertex_index
            vertex = mesh.vertices[vertex_index]
            unmapped_groups = [
                group.group
                for group in vertex.groups
                if group.weight > 0
                and group.group not in group_bones
                and obj.vertex_groups[group.group].name not in MMD_NON_BONE_VERTEX_GROUPS
            ]
            if unmapped_groups:
                raise ValueError(
                    f"{obj.name}: vertex {vertex_index} memiliki weight pada "
                    f"vertex group yang tidak terpetakan: {unmapped_groups}"
                )
            influences = [
                (group_bones[group.group], float(group.weight))
                for group in vertex.groups
                if group.group in group_bones and group.weight > 0
            ]
            total = sum(weight for _, weight in influences)
            if not influences or total <= 0 or not math.isfinite(total):
                raise ValueError(
                    f"{obj.name}: vertex {vertex_index} tidak memiliki weight ke skeleton utama."
                )
            point = transform @ vertex.co
            corner_normal = (
                mesh.corner_normals[loop_index].vector
                if hasattr(mesh, "corner_normals")
                else mesh.loops[loop_index].normal
            )
            normal = (normal_transform @ corner_normal).normalized()
            face.append(len(positions))
            positions.append([float(point.x), float(point.y), float(point.z)])
            normals.append([float(normal.x), float(normal.y), float(normal.z)])
            uvs.append(
                [float(value) for value in uv_layer.data[loop_index].uv]
                if uv_layer else [0.0, 0.0]
            )
            weights.append([
                [bone_index, weight / total]
                for bone_index, weight in influences
            ])
        triangles.append(face)
        triangle_materials.append(int(triangle.material_index))

    materials = [slot.material.name if slot.material else None for slot in obj.material_slots]
    material_textures = [
        _base_color_texture_path(slot.material)
        for slot in obj.material_slots
    ]
    return {
        "name": obj.name,
        "positions": positions,
        "normals": normals,
        "uv": uvs,
        "bone_weights": weights,
        "triangles": triangles,
        "triangle_materials": triangle_materials,
        "materials": materials,
        "material_textures": material_textures,
    }


def _clear_scene_preserving_preferences():
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    for datablocks in (
        bpy.data.meshes,
        bpy.data.armatures,
        bpy.data.curves,
        bpy.data.materials,
        bpy.data.images,
        bpy.data.cameras,
        bpy.data.lights,
    ):
        for datablock in list(datablocks):
            if datablock.users == 0:
                datablocks.remove(datablock)


def export_source(source, template, output, force=False):
    _clear_scene_preserving_preferences()
    _import_source(source)
    rigs = [obj for obj in bpy.data.objects if obj.type == "ARMATURE"]
    meshes = [obj for obj in bpy.data.objects if obj.type == "MESH"]
    if not meshes:
        raise ValueError("File sumber tidak memiliki mesh 3D.")
    if rigs and any(
        mod.type == "ARMATURE" and mod.object in rigs
        for mesh in meshes
        for mod in mesh.modifiers
    ):
        rig = _primary_rig(meshes, rigs)
        _bind_static_meshes(meshes, rig)
    else:
        rig = _create_static_rig(meshes)
    rig.data.pose_position = "REST"
    _materialize_image_files(meshes, output, source)

    source_bones = list(rig.data.bones)
    bone_ids = {bone.name: index for index, bone in enumerate(source_bones)}
    bones = []
    for index, bone in enumerate(source_bones):
        bind_world = rig.matrix_world @ bone.matrix_local
        bones.append({
            "index": index,
            "name": bone.name,
            "parent": bone_ids.get(bone.parent.name) if bone.parent else None,
            "bind_world": _matrix_rows(bind_world),
            "inverse_bind": _matrix_rows(bind_world.inverted()),
        })

    included_meshes = []
    excluded_meshes = []
    for obj in meshes:
        if any(mod.type == "ARMATURE" and mod.object == rig for mod in obj.modifiers):
            included_meshes.append(_mesh_data(obj, rig, bone_ids))
        else:
            excluded_meshes.append({
                "name": obj.name,
                "reason": "mesh tidak terhubung ke skeleton utama",
            })
    if not included_meshes:
        raise ValueError("Tidak ada mesh yang dapat diekspor dari skeleton utama.")
    if not any(
        texture
        for mesh in included_meshes
        for texture in mesh["material_textures"]
    ):
        print(
            "Peringatan: sumber tidak menyediakan tekstur Base Color yang dapat "
            "dipakai; preview Blender akan menampilkan warna material pengganti."
        )

    target = _read_target_skeleton(template)
    result = {
        "schema_version": 1,
        "coordinate_space": "blender_world_rest",
        "source": str(source.resolve()),
        "source_format": source.suffix.lower()[1:],
        "template": str(template.resolve()),
        "target_skeleton": target,
        "source_skeleton": {
            "name": rig.name,
            "bones": bones,
        },
        "meshes": included_meshes,
        "excluded_meshes": excluded_meshes,
        "retargeting": {
            "status": "needs_mapping",
            "mapping": None,
        },
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w" if force else "x", encoding="utf-8") as file:
        file.write(json.dumps(result, ensure_ascii=False))
    print(
        f"Ekspor sumber selesai: {len(included_meshes)} mesh, "
        f"{len(bones)} tulang sumber, {target['bone_count']} tulang target -> {output}"
    )


def main():
    args = _arguments()
    if not args.source.is_file():
        raise FileNotFoundError(f"File model sumber tidak ditemukan: {args.source}")
    if not args.template.is_file():
        raise FileNotFoundError(f"File MOD template tidak ditemukan: {args.template}")
    if args.output.exists() and not args.force:
        raise FileExistsError(f"File output sudah ada: {args.output}")
    try:
        export_source(args.source, args.template, args.output, force=args.force)
    except MmdToolsUnavailableError as error:
        print(f"Error: {error}", file=sys.stderr)
        raise SystemExit(1) from error


if __name__ == "__main__":
    main()
