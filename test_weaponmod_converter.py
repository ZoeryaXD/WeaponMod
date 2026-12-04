import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import weaponmod_converter as converter


class WeaponModConverterTests(unittest.TestCase):
    def test_arc_round_trip_preserves_entry_payloads(self):
        source = ROOT / "120.arc"
        original_version, original_entries = converter.read_arc(source)
        with tempfile.TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)
            unpacked = temp / "unpacked"
            rebuilt = temp / "rebuilt.arc"
            converter.unpack_arc(source, unpacked)
            converter.pack_arc(unpacked, rebuilt)
            version, entries = converter.read_arc(rebuilt)

        self.assertEqual(version, converter.GU_ARC_VERSION)
        self.assertEqual(original_version, version)
        self.assertEqual(
            [(entry["path"], entry["type_hash"], entry["data"]) for entry in original_entries],
            [(entry["path"], entry["type_hash"], entry["data"]) for entry in entries],
        )

    def test_arc_pack_replaces_mod_and_texture_entries_without_mutating_source(self):
        source = ROOT / "025.arc"
        _, original_entries = converter.read_arc(source)
        target_entry = next(
            entry for entry in original_entries
            if converter.TYPE_EXTENSIONS.get(int(entry["type_hash"])) == ".mod"
            and str(entry["path"]).replace("\\", "/").endswith("/ken025")
        )
        texture_entry = next(
            entry for entry in original_entries
            if converter.TYPE_EXTENSIONS.get(int(entry["type_hash"])) == ".tex"
            and str(entry["path"]).replace("\\", "/").endswith("/swo025_BM")
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)
            work = temp / "unpacked"
            output_arc = temp / "replacement.arc"
            replacement_input = temp / "ken025_source.mod"
            replacement_json = temp / "ken025_positions.json"
            replacement_mod = temp / "ken025_replacement.mod"
            replacement_texture = temp / "swo025_BM_replacement.tex"
            texture_png = temp / "swo025_BM.png"
            converter.unpack_arc(source, work)

            positions = converter.decode_mod_positions(bytes(target_entry["data"]))
            positions["Mesh_000"][0][0] += 0.1
            replacement_input.write_bytes(bytes(target_entry["data"]))
            replacement_json.write_text(json.dumps({
                "schema_version": 1,
                "coordinate_space": "blender_local_x90",
                "meshes": positions,
            }), encoding="utf-8")
            converter.patch_mod_positions(
                replacement_input,
                replacement_json,
                replacement_mod,
            )
            replacement_payload = replacement_mod.read_bytes()
            texture_template = work / "weapon" / "w07" / "swo025" / "swo025_BM.tex"
            texture_info = converter.parse_tex(texture_template.read_bytes())
            image = converter.decode_tex_mip(texture_info)
            image[0, 0, :3] = [255, 0, 255]
            Image.fromarray(image, mode="RGBA").save(texture_png)
            texture_payload = converter.encode_tex_image(texture_png, texture_template)
            replacement_texture.write_bytes(texture_payload)

            original_work_mod = work / "weapon" / "w07" / "swo025" / "ken025.mod"
            original_work_bytes = original_work_mod.read_bytes()
            original_work_texture = texture_template.read_bytes()
            converter.pack_arc(
                work,
                output_arc,
                replace_entry=str(target_entry["path"]),
                replacement_mod=replacement_mod,
                replace_files=[(str(texture_entry["path"]), replacement_texture)],
            )
            self.assertEqual(original_work_mod.read_bytes(), original_work_bytes)
            self.assertEqual(texture_template.read_bytes(), original_work_texture)
            _, rebuilt_entries = converter.read_arc(output_arc)

        rebuilt = {
            (str(entry["path"]), int(entry["type_hash"])): bytes(entry["data"])
            for entry in rebuilt_entries
        }
        original = {
            (str(entry["path"]), int(entry["type_hash"])): bytes(entry["data"])
            for entry in original_entries
        }
        target_key = (str(target_entry["path"]), int(target_entry["type_hash"]))
        texture_key = (str(texture_entry["path"]), int(texture_entry["type_hash"]))
        self.assertEqual(rebuilt[target_key], replacement_payload)
        self.assertNotEqual(rebuilt[target_key], original[target_key])
        self.assertEqual(rebuilt[texture_key], texture_payload)
        self.assertNotEqual(rebuilt[texture_key], original[texture_key])
        self.assertEqual(
            {key: data for key, data in rebuilt.items() if key not in (target_key, texture_key)},
            {key: data for key, data in original.items() if key not in (target_key, texture_key)},
        )

    def test_arc_pack_replaces_multiple_mod_entries(self):
        source = ROOT / "025.arc"
        _, original_entries = converter.read_arc(source)
        mod_entries = [
            entry for entry in original_entries
            if converter.TYPE_EXTENSIONS.get(int(entry["type_hash"])) == ".mod"
        ][:2]
        self.assertEqual(len(mod_entries), 2)

        with tempfile.TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)
            work = temp / "unpacked"
            output_arc = temp / "multiple_mods.arc"
            converter.unpack_arc(source, work)
            replacements = []
            expected = {}
            for index, entry in enumerate(mod_entries):
                source_mod = work / Path(str(entry["path"])).with_suffix(".mod")
                output_mod = temp / f"replacement_{index}.mod"
                output_mod.write_bytes(
                    converter.disable_mod_meshes(source_mod.read_bytes())
                )
                replacements.append((str(entry["path"]), output_mod))
                expected[(str(entry["path"]), int(entry["type_hash"]))] = (
                    output_mod.read_bytes()
                )
            converter.pack_arc(work, output_arc, replace_files=replacements)
            _, packed_entries = converter.read_arc(output_arc)

        packed = {
            (str(entry["path"]), int(entry["type_hash"])): bytes(entry["data"])
            for entry in packed_entries
        }
        for key, payload in expected.items():
            self.assertEqual(packed[key], payload)

    def test_mrl_texture_reference_can_be_split_without_changing_other_data(self):
        _, entries = converter.read_arc(ROOT / "025.arc")
        mrls = {
            str(entry["path"]).split("\\")[-1]: bytes(entry["data"])
            for entry in entries
            if converter.TYPE_EXTENSIONS.get(int(entry["type_hash"])) == ".mrl"
        }
        saya = mrls["saya025"]
        info = converter.parse_mrl(saya)
        old_path = "weapon\\w07\\swo025\\swo025_BM"
        new_path = "weapon\\w07\\swo025\\swo025_ZM"

        self.assertEqual(info["materials"], 3)
        self.assertEqual(info["textures"], 4)
        self.assertIn(old_path, info["texture_paths"])
        updated = converter.replace_mrl_texture_path(saya, old_path, new_path)
        updated_info = converter.parse_mrl(updated)
        self.assertIn(new_path, updated_info["texture_paths"])
        self.assertNotIn(old_path, updated_info["texture_paths"])
        self.assertEqual(len(updated), len(saya))

        changed_offsets = {
            index for index, (before, after) in enumerate(zip(saya, updated))
            if before != after
        }
        path_index = info["texture_paths"].index(old_path)
        path_offset = (
            converter.MRL_TEXTURE_TABLE_OFFSET
            + path_index * converter.MRL_TEXTURE_RECORD_SIZE
        )
        self.assertTrue(changed_offsets)
        self.assertTrue(
            changed_offsets.issubset(
                set(range(path_offset, path_offset + converter.MRL_TEXTURE_NAME_SIZE))
            )
        )

        shorter_path = "weapon\\w07\\swo025\\BM"
        shorter = converter.replace_mrl_texture_path(saya, old_path, shorter_path)
        self.assertIn(shorter_path, converter.parse_mrl(shorter)["texture_paths"])
        self.assertEqual(len(shorter), len(saya))
        with self.assertRaises(ValueError):
            converter.replace_mrl_texture_path(saya, old_path, "x" * 65)
        with self.assertRaises(ValueError):
            converter.replace_mrl_texture_path(saya, "missing_path", new_path)

    def test_mrl_transparency_matches_weapon_experiment_and_is_idempotent(self):
        for source_arc, expected_arc in (
            ("025.arc", "025_custom.arc"),
            ("120.arc", "120_custom.arc"),
        ):
            with self.subTest(archive=source_arc):
                _, source_entries = converter.read_arc(ROOT / source_arc)
                _, expected_entries = converter.read_arc(ROOT / expected_arc)
                expected = {
                    (str(entry["path"]), int(entry["type_hash"])): bytes(entry["data"])
                    for entry in expected_entries
                }
                for entry in source_entries:
                    if converter.TYPE_EXTENSIONS.get(int(entry["type_hash"])) != ".mrl":
                        continue
                    key = (str(entry["path"]), int(entry["type_hash"]))
                    original = bytes(entry["data"])
                    if original == expected[key]:
                        continue
                    transparent = converter.make_mrl_transparent(original)
                    self.assertEqual(transparent, expected[key])
                    self.assertEqual(
                        converter.make_mrl_transparent(transparent),
                        transparent,
                    )

    def test_mrl_transparency_supports_alpha_test_and_half_specular_materials(self):
        for archive_name, model_name in (("001.arc", "ken001"), ("002.arc", "one002")):
            with self.subTest(archive=archive_name):
                _, entries = converter.read_arc(ROOT / archive_name)
                source = next(
                    bytes(entry["data"])
                    for entry in entries
                    if converter.TYPE_EXTENSIONS.get(int(entry["type_hash"])) == ".mrl"
                    and str(entry["path"]).endswith(model_name)
                )
                updated = converter.make_mrl_transparent(source)
                material_offset = int.from_bytes(updated[0x18:0x1C], "little")
                material_count = int.from_bytes(updated[8:12], "little")
                for index in range(material_count):
                    offset = material_offset + index * 60
                    words = struct.unpack_from("<15I", updated, offset)
                    self.assertEqual(words[3], converter.MRL_BLEND_STATE)
                    self.assertEqual(words[4], converter.MRL_BLEND_DEPTH_STATE)
                    self.assertEqual(words[7], converter.MRL_BLEND_FLAGS)
                    block = updated[words[13]:words[13] + words[2]]
                    self.assertEqual(
                        struct.unpack_from("<3f", block, 368),
                        (0.0, 0.0, 0.0),
                    )

    def test_mrl_transparency_handles_weapon_fixture_materials(self):
        for archive_name in ("001.arc", "002.arc", "025.arc", "120.arc"):
            _, entries = converter.read_arc(ROOT / archive_name)
            for entry in entries:
                if converter.TYPE_EXTENSIONS.get(int(entry["type_hash"])) != ".mrl":
                    continue
                with self.subTest(archive=archive_name, path=entry["path"]):
                    source = bytes(entry["data"])
                    transparent = converter.make_mrl_transparent(source)
                    self.assertEqual(len(transparent), len(source))
                    self.assertEqual(
                        converter.make_mrl_transparent(transparent),
                        transparent,
                    )

    def test_arc_pack_replaces_transparent_texture_and_mrl_together(self):
        source = ROOT / "025.arc"
        _, original_entries = converter.read_arc(source)
        texture_entry = next(
            entry for entry in original_entries
            if converter.TYPE_EXTENSIONS.get(int(entry["type_hash"])) == ".tex"
            and str(entry["path"]).endswith("swo025_BM")
        )
        mrl_entry = next(
            entry for entry in original_entries
            if converter.TYPE_EXTENSIONS.get(int(entry["type_hash"])) == ".mrl"
            and str(entry["path"]).endswith("ken025")
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)
            work = temp / "unpacked"
            output_arc = temp / "transparent.arc"
            texture_output = temp / "swo025_BM_transparent.tex"
            mrl_output = temp / "ken025_transparent.mrl"
            converter.unpack_arc(source, work)
            expected_texture = converter.apply_tex_opacity(
                bytes(texture_entry["data"]),
                0.5,
            )
            expected_mrl = converter.make_mrl_transparent(bytes(mrl_entry["data"]))
            texture_output.write_bytes(expected_texture)
            mrl_output.write_bytes(expected_mrl)

            converter.pack_arc(
                work,
                output_arc,
                replace_files=[
                    (str(texture_entry["path"]), texture_output),
                    (str(mrl_entry["path"]), mrl_output),
                ],
            )
            _, rebuilt_entries = converter.read_arc(output_arc)

        rebuilt = {
            (str(entry["path"]), int(entry["type_hash"])): bytes(entry["data"])
            for entry in rebuilt_entries
        }
        original = {
            (str(entry["path"]), int(entry["type_hash"])): bytes(entry["data"])
            for entry in original_entries
        }
        texture_key = (str(texture_entry["path"]), int(texture_entry["type_hash"]))
        mrl_key = (str(mrl_entry["path"]), int(mrl_entry["type_hash"]))
        self.assertEqual(rebuilt[texture_key], expected_texture)
        self.assertEqual(rebuilt[mrl_key], expected_mrl)
        self.assertEqual(
            {key: data for key, data in rebuilt.items() if key not in (texture_key, mrl_key)},
            {key: data for key, data in original.items() if key not in (texture_key, mrl_key)},
        )

    def test_tex_opacity_preserves_color_and_scales_bc3_alpha(self):
        _, entries = converter.read_arc(ROOT / "025.arc")
        source = next(
            bytes(entry["data"])
            for entry in entries
            if converter.TYPE_EXTENSIONS.get(int(entry["type_hash"])) == ".tex"
            and str(entry["path"]).endswith("_BM")
        )
        original_info = converter.parse_tex(source)
        self.assertEqual(original_info["format"], 0x17)

        half_opacity = converter.apply_tex_opacity(source, 0.5)
        original_image = converter.decode_tex_mip(original_info)
        updated_image = converter.decode_tex_mip(converter.parse_tex(half_opacity))

        self.assertTrue(np.array_equal(original_image[:, :, :3], updated_image[:, :, :3]))
        self.assertLess(
            int(updated_image[:, :, 3].mean()),
            int(original_image[:, :, 3].mean()),
        )
        self.assertEqual(converter.apply_tex_opacity(source, 1.0), source)
        with self.assertRaises(ValueError):
            converter.apply_tex_opacity(source, 1.1)

    def test_auto_texture_compression_and_manual_resize_preserve_alpha(self):
        template = ROOT / "work" / "025" / "weapon" / "w07" / "swo025" / "swo025_BM.tex"
        with tempfile.TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)
            opaque_path = temp / "opaque.png"
            Image.new("RGBA", (512, 256), (220, 100, 40, 255)).save(opaque_path)
            opaque_tex = converter.parse_tex(converter.encode_tex_image(
                opaque_path,
                template,
                compression="auto",
                max_dimension=256,
            ))
            self.assertEqual((opaque_tex["width"], opaque_tex["height"]), (256, 128))
            self.assertEqual(opaque_tex["format"], converter.GU_TEXTURE_FORMAT_IDS["bc1"])

            alpha_image = Image.new("RGBA", (512, 256), (220, 100, 40, 255))
            alpha_image.putpixel((0, 0), (220, 100, 40, 64))
            alpha_path = temp / "alpha.png"
            alpha_image.save(alpha_path)
            alpha_tex = converter.parse_tex(converter.encode_tex_image(
                alpha_path,
                template,
                compression="auto",
                max_dimension=256,
            ))
            self.assertEqual((alpha_tex["width"], alpha_tex["height"]), (256, 128))
            self.assertEqual(alpha_tex["format"], converter.GU_TEXTURE_FORMAT_IDS["bc3"])
            decoded_alpha = converter.decode_tex_mip(alpha_tex)[:, :, 3]
            self.assertLess(int(decoded_alpha.min()), 255)

            oversized_image = np.zeros((2, 8192, 4), dtype=np.uint8)
            resized_tex = converter.parse_tex(converter.encode_tex_rgba(
                oversized_image,
                template,
                compression="auto",
                max_dimension=256,
            ))
            self.assertEqual((resized_tex["width"], resized_tex["height"]), (256, 1))

    def test_mod_preview_json_contains_reconstructed_triangles(self):
        template = ROOT / "work" / "025" / "weapon" / "w07" / "swo025" / "ken025.mod"
        data = template.read_bytes()
        info = converter.parse_mod(data)
        meshes = converter.decode_mod_preview(data)
        self.assertEqual(len(meshes), len(info["mesh_table"]))
        self.assertEqual(
            sum(len(mesh["triangles"]) for mesh in meshes),
            info["edges"],
        )
        preview_names = {mesh["name"] for mesh in meshes}
        for mesh in meshes:
            self.assertTrue(mesh["triangles"])
            self.assertTrue(all(
                0 <= index < len(mesh["positions"])
                for triangle in mesh["triangles"]
                for index in triangle
            ))
            self.assertEqual(len(mesh["normals"]), len(mesh["positions"]))
            self.assertTrue(all(
                np.isclose(np.linalg.norm(normal), 1.0, atol=1e-5)
                for normal in mesh["normals"]
            ))
            self.assertIn("uvs", mesh)
            if mesh["uvs"] is not None:
                self.assertEqual(len(mesh["uvs"]), len(mesh["positions"]))
                self.assertTrue(all(
                    len(uv) == 2 and all(np.isfinite(value) for value in uv)
                    for uv in mesh["uvs"]
                ))
                mesh_info = info["mesh_table"][int(mesh["name"].split("_")[1])]
                uv_offset = converter.MOD_PREVIEW_UV_OFFSETS[int(mesh_info["format"])]
                vertex_offset = (
                    int(info["vertex_buffer_offset"])
                    + int(mesh_info["stream_offset"])
                    + int(mesh_info["vertex_start"]) * int(mesh_info["stride"])
                )
                first_uv = struct.unpack_from("<2e", data, vertex_offset + uv_offset)
                np.testing.assert_allclose(
                    mesh["uvs"][0],
                    [first_uv[0], 1.0 - first_uv[1]],
                    atol=1e-6,
                )
        preview_formats = {
            int(mesh_info["format"])
            for mesh_info in info["mesh_table"]
            if f"Mesh_{int(mesh_info['id']):03d}" in preview_names
        }
        self.assertIn(0xB3921020, preview_formats)
        self.assertIn(0xCBF6C01A, preview_formats)
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "reference.json"
            converter.export_mod_preview_json(template, output)
            payload = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(payload["coordinate_space"], "target_blender_rest")
        self.assertEqual(len(payload["meshes"]), len(meshes))

    def test_two027_preview_decodes_c31f_uvs_when_arc_fixture_is_available(self):
        source = ROOT / "arc" / "w00" / "027.arc"
        if not source.is_file():
            self.skipTest("Fixture ARC w00/027 tidak tersedia.")
        _, entries = converter.read_arc(source)
        mod_entry = next(
            entry for entry in entries
            if converter.TYPE_EXTENSIONS.get(int(entry["type_hash"])) == ".mod"
            and str(entry["path"]).replace("\\", "/").endswith("/two027")
        )
        data = bytes(mod_entry["data"])
        info = converter.parse_mod(data)
        previews = converter.decode_mod_preview(data)
        previews_by_name = {mesh["name"]: mesh for mesh in previews}
        c31f_meshes = [
            mesh for mesh in info["mesh_table"]
            if int(mesh["format"]) == 0xC31F201D
        ]
        self.assertTrue(c31f_meshes)
        self.assertTrue(all(
            previews_by_name[f"Mesh_{int(mesh['id']):03d}"]["uvs"] is not None
            for mesh in c31f_meshes
        ))

    def test_preview_decodes_additional_weapon_vertex_formats(self):
        samples = (
            ("w00/176.arc", "two176", {0x0CB68015: None, 0x14D40022: 20}),
            ("w00/100.arc", "two100", {0xA013501F: 16}),
            ("w02/054.arc", "ham054", {0x64593025: 20}),
            ("w03/034.arc", "lan034", {0x1B9A2021: 20}),
            ("w07/033.arc", "saya033", {0x707FB01C: 16}),
        )
        for arc_path, mod_stem, expected_offsets in samples:
            source = ROOT / "arc" / Path(arc_path)
            with self.subTest(arc=arc_path):
                if not source.is_file():
                    self.skipTest(f"Fixture ARC {arc_path} tidak tersedia.")
                _, entries = converter.read_arc(source)
                mod_entry = next(
                    entry for entry in entries
                    if converter.TYPE_EXTENSIONS.get(int(entry["type_hash"])) == ".mod"
                    and str(entry["path"]).replace("\\", "/").endswith(f"/{mod_stem}")
                )
                data = bytes(mod_entry["data"])
                info = converter.parse_mod(data)
                previews = {
                    mesh["name"]: mesh for mesh in converter.decode_mod_preview(data)
                }
                found_formats = set()
                for mesh_info in info["mesh_table"]:
                    format_id = int(mesh_info["format"])
                    if format_id not in expected_offsets:
                        continue
                    found_formats.add(format_id)
                    preview = previews[f"Mesh_{int(mesh_info['id']):03d}"]
                    uv_offset = expected_offsets[format_id]
                    if uv_offset is None:
                        self.assertIsNone(preview["uvs"])
                        continue
                    vertex_offset = (
                        int(info["vertex_buffer_offset"])
                        + int(mesh_info["stream_offset"])
                        + int(mesh_info["vertex_start"]) * int(mesh_info["stride"])
                    )
                    first_uv = struct.unpack_from("<2e", data, vertex_offset + uv_offset)
                    np.testing.assert_allclose(
                        preview["uvs"][0],
                        [first_uv[0], 1.0 - first_uv[1]],
                        atol=1e-6,
                    )
                self.assertEqual(found_formats, set(expected_offsets))

    def test_025_weapon_models_roundtrip_and_patch_supported_vertex_formats(self):
        _, entries = converter.read_arc(ROOT / "025.arc")
        models = {
            str(entry["path"]).split("\\")[-1]: bytes(entry["data"])
            for entry in entries
            if converter.TYPE_EXTENSIONS.get(int(entry["type_hash"])) == ".mod"
        }
        expected_formats = {
            0xB0983013: 12,
            0xD877801B: 32,
            0xCBF6C01A: 24,
            0xDB7DA014: 16,
            0xB3921020: 36,
        }
        for model_name, data in models.items():
            with self.subTest(model=model_name):
                info = converter.parse_mod(data)
                decoded = converter.decode_mod_positions(data)
                self.assertEqual(
                    sum(len(mesh_points) for mesh_points in decoded.values()),
                    int(info["vertices"]),
                )
                with tempfile.TemporaryDirectory() as temp_dir:
                    temp = Path(temp_dir)
                    source = temp / (model_name + ".mod")
                    source.write_bytes(data)
                    coordinates = temp / "positions.json"
                    coordinates.write_text(json.dumps({
                        "schema_version": 1,
                        "coordinate_space": "blender_local_x90",
                        "meshes": decoded,
                    }), encoding="utf-8")
                    unchanged = temp / "unchanged.mod"
                    converter.patch_mod_positions(source, coordinates, unchanged)
                    self.assertEqual(unchanged.read_bytes(), data)

                if model_name != "ken025":
                    continue
                actual_formats = {
                    int(mesh["format"]): int(mesh["stride"])
                    for mesh in info["mesh_table"]
                }
                self.assertEqual(actual_formats, {
                    format_id: stride
                    for format_id, stride in expected_formats.items()
                    if format_id in actual_formats
                })

                position_mesh = next(
                    item for item in info["mesh_table"]
                    if int(item["format"]) == 0xCBF6C01A
                )
                alternate_format_data = bytearray(data)
                struct.pack_into(
                    "<I",
                    alternate_format_data,
                    int(info["meshes_offset"]) + int(position_mesh["id"]) * 48 + 20,
                    0xC31F201D,
                )
                self.assertEqual(
                    converter.decode_mod_positions(bytes(alternate_format_data)),
                    decoded,
                )

                for format_id in expected_formats:
                    mesh = next(
                        item for item in info["mesh_table"]
                        if int(item["format"]) == format_id
                    )
                    changed_positions = converter.decode_mod_positions(data)
                    changed_positions[f"Mesh_{int(mesh['id']):03d}"][0][0] += 0.1
                    with tempfile.TemporaryDirectory() as temp_dir:
                        temp = Path(temp_dir)
                        source = temp / "ken025.mod"
                        source.write_bytes(data)
                        coordinates = temp / "positions.json"
                        coordinates.write_text(json.dumps({
                            "schema_version": 1,
                            "coordinate_space": "blender_local_x90",
                            "meshes": changed_positions,
                        }), encoding="utf-8")
                        changed = temp / "changed.mod"
                        converter.patch_mod_positions(source, coordinates, changed)
                        modified = changed.read_bytes()

                    vertex_offset = (
                        int(info["vertex_buffer_offset"])
                        + int(mesh["stream_offset"])
                        + int(mesh["vertex_start"]) * int(mesh["stride"])
                    )
                    changed_offsets = {
                        index for index, (before, after) in enumerate(zip(data, modified))
                        if before != after
                    }
                    self.assertTrue(changed_offsets)
                    self.assertTrue(
                        changed_offsets.issubset(set(range(vertex_offset, vertex_offset + 6)))
                    )
                    self.assertEqual(len(modified), len(data))

    def test_disabling_mod_meshes_only_zeros_mesh_index_counts(self):
        _, entries = converter.read_arc(ROOT / "025.arc")
        source = next(
            bytes(entry["data"])
            for entry in entries
            if converter.TYPE_EXTENSIONS.get(int(entry["type_hash"])) == ".mod"
            and str(entry["path"]).endswith("saya025")
        )
        original_info = converter.parse_mod(source)
        disabled = converter.disable_mod_meshes(source)
        disabled_info = converter.parse_mod(disabled)

        self.assertEqual(len(disabled), len(source))
        self.assertEqual(disabled_info["indices"], original_info["indices"])
        self.assertEqual(disabled_info["vertices"], original_info["vertices"])
        self.assertEqual(disabled_info["bone_table"], original_info["bone_table"])
        self.assertTrue(disabled_info["mesh_table"])
        self.assertTrue(all(mesh["index_count"] == 0 for mesh in disabled_info["mesh_table"]))
        changed_offsets = {
            index for index, (before, after) in enumerate(zip(source, disabled))
            if before != after
        }
        permitted_offsets = {
            int(original_info["meshes_offset"]) + int(mesh["id"]) * 48 + 28 + byte
            for mesh in original_info["mesh_table"]
            for byte in range(4)
        }
        self.assertTrue(changed_offsets)
        self.assertTrue(changed_offsets.issubset(permitted_offsets))

    def test_w01_and_w07_templates_expose_retarget_skeleton_hierarchies(self):
        expected = {
            "002.arc": ("one002", [(0, None), (1, 0)]),
            "001.arc": ("ken001", [(0, None), (1, 0), (2, 0), (3, 2)]),
        }
        for archive_name, (model_name, hierarchy) in expected.items():
            with self.subTest(archive=archive_name):
                _, entries = converter.read_arc(ROOT / archive_name)
                model = next(
                    bytes(entry["data"])
                    for entry in entries
                    if converter.TYPE_EXTENSIONS.get(int(entry["type_hash"])) == ".mod"
                    and str(entry["path"]).replace("\\", "/").endswith(model_name)
                )
                info = converter.parse_mod(model)
                self.assertEqual(
                    [(bone["id"], bone["parent"]) for bone in info["bone_table"]],
                    hierarchy,
                )
                self.assertTrue(all(len(bone["absolute_matrix"]) == 16 for bone in info["bone_table"]))

    def test_writer_preserves_rigid_assignments_to_three_target_bones(self):
        _, entries = converter.read_arc(ROOT / "arc" / "w14" / "001.arc")
        shield_data = next(
            bytes(entry["data"])
            for entry in entries
            if converter.TYPE_EXTENSIONS.get(int(entry["type_hash"])) == ".mod"
            and str(entry["path"]).replace("\\", "/").endswith("/sld001")
        )
        shield_info = converter.parse_mod(shield_data)
        self.assertEqual(shield_info["bones"], 3)

        with tempfile.TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)
            template_data = bytearray(shield_data)
            bones_offset = int(shield_info["bones_offset"])
            template_data[bones_offset + 24], template_data[bones_offset + 48] = 2, 1
            template = temp / "three_bone_template.mod"
            template.write_bytes(template_data)
            template_info = converter.parse_mod(template_data)
            target_bones = [
                {
                    "index": index,
                    "id": bone["id"],
                    "parent": bone["parent"],
                    "local_matrix": list(bone["local_matrix"]),
                    "absolute_matrix": list(bone["absolute_matrix"]),
                }
                for index, bone in enumerate(template_info["bone_table"])
            ]
            bind_matrices = converter._target_bone_world_matrices(
                template_info["bone_table"]
            )
            source_bones = []
            for index, (bone, bind_matrix) in enumerate(
                zip(template_info["bone_table"], bind_matrices)
            ):
                source_bones.append({
                    "index": index,
                    "name": f"SourceBone_{index}",
                    "parent": bone["parent"],
                    "bind_world": bind_matrix.tolist(),
                    "inverse_bind": np.linalg.inv(bind_matrix).tolist(),
                })
            positions = []
            bone_weights = []
            triangles = []
            for index in range(3):
                offset = index * 0.3
                vertex_start = len(positions)
                positions.extend([
                    [offset, 0.0, 0.0],
                    [offset + 0.2, 0.0, 0.0],
                    [offset, 0.2, 0.0],
                ])
                bone_weights.extend([[[index, 1.0]]] * 3)
                triangles.append([
                    vertex_start,
                    vertex_start + 1,
                    vertex_start + 2,
                ])
            source_payload = {
                "schema_version": 1,
                "coordinate_space": "blender_world_rest",
                "source": "synthetic-three-bone-source",
                "source_format": "synthetic",
                "template": str(template),
                "source_skeleton": {"name": "SourceRig", "bones": source_bones},
                "target_skeleton": {
                    "bone_count": len(target_bones),
                    "bones": target_bones,
                },
                "meshes": [{
                    "name": "RigidParts",
                    "positions": positions,
                    "normals": [[0.0, 0.0, 1.0]] * len(positions),
                    "uv": [
                        [0.0, 0.0], [1.0, 0.0], [0.0, 1.0],
                    ] * 3,
                    "bone_weights": bone_weights,
                    "triangles": triangles,
                }],
            }
            source = temp / "three_bone_source.json"
            source.write_text(json.dumps(source_payload), encoding="utf-8")
            bone_map_path = temp / "three_bone_map.json"
            converter.create_bone_map_template(source, bone_map_path)
            bone_map = json.loads(bone_map_path.read_text(encoding="utf-8"))
            for mapping in bone_map["mapping"]:
                mapping["target_index"] = mapping["source_index"]
            bone_map_path.write_text(json.dumps(bone_map), encoding="utf-8")
            retargeted = temp / "three_bone_retargeted.json"
            converter.retarget_weapon_source_json(
                source,
                retargeted,
                bone_mode="manual",
                bone_map_path=bone_map_path,
                scale_mode="factor",
            )
            output = temp / "three_bone_output.mod"
            converter.build_weapon_mod_from_json(retargeted, output)

            output_data = output.read_bytes()
            output_info = converter.parse_mod(output_data)
            self.assertEqual(
                [bone["id"] for bone in output_info["bone_table"]],
                [0, 2, 1],
            )
            self.assertEqual(output_info["meshes"], 1)
            mesh = output_info["mesh_table"][0]
            vertex_start = (
                int(output_info["vertex_buffer_offset"])
                + int(mesh["stream_offset"])
                + int(mesh["vertex_start"]) * int(mesh["stride"])
            )
            encoded_bones = [
                struct.unpack_from(
                    "<H",
                    output_data,
                    vertex_start + vertex_index * int(mesh["stride"]) + 6,
                )[0]
                for vertex_index in range(int(mesh["vertex_count"]))
            ]
            self.assertEqual(encoded_bones, [0] * 3 + [2] * 3 + [1] * 3)
            envelope_offset = (
                int(output_info["meshes_offset"])
                + int(output_info["meshes"]) * 48
            )
            self.assertEqual(
                struct.unpack_from("<I", output_data, envelope_offset)[0],
                0,
            )

            mixed_payload = json.loads(retargeted.read_text(encoding="utf-8"))
            mixed_payload["meshes"][0]["bone_weights"][0] = [
                [0, 0.5],
                [1, 0.5],
            ]
            mixed_json = temp / "mixed_weight_retargeted.json"
            mixed_json.write_text(json.dumps(mixed_payload), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "satu influence penuh per vertex"):
                converter.build_weapon_mod_from_json(
                    mixed_json,
                    temp / "unsupported_mixed_weight.mod",
                )

    def test_retarget_json_auto_root_fit_and_manual_mapping(self):
        template = ROOT / "work" / "002" / "weapon" / "w01" / "one002" / "one002.mod"
        target_info = converter.parse_mod(template.read_bytes())
        payload = {
            "schema_version": 1,
            "coordinate_space": "blender_world_rest",
            "source": "synthetic-source.fbx",
            "source_format": "fbx",
            "template": str(template),
            "source_skeleton": {
                "name": "SourceRig",
                "bones": [{
                    "index": 0,
                    "name": "body",
                    "parent": None,
                    "bind_world": [
                        [1.0, 0.0, 0.0, 0.0],
                        [0.0, 1.0, 0.0, 0.0],
                        [0.0, 0.0, 1.0, 0.0],
                        [0.0, 0.0, 0.0, 1.0],
                    ],
                    "inverse_bind": [
                        [1.0, 0.0, 0.0, 0.0],
                        [0.0, 1.0, 0.0, 0.0],
                        [0.0, 0.0, 1.0, 0.0],
                        [0.0, 0.0, 0.0, 1.0],
                    ],
                }],
            },
            "target_skeleton": {
                "bone_count": target_info["bones"],
                "bones": [
                    {
                        "index": index,
                        "id": bone["id"],
                        "parent": bone["parent"],
                        "local_matrix": list(bone["local_matrix"]),
                        "absolute_matrix": list(bone["absolute_matrix"]),
                    }
                    for index, bone in enumerate(target_info["bone_table"])
                ],
            },
            "meshes": [{
                "name": "SourceMesh",
                "positions": [[0.0, 0.0, 0.0], [0.0, 0.0, 0.2], [0.2, 0.0, 0.0]],
                "normals": [[0.0, 0.0, 1.0]] * 3,
                "uv": [[0.0, 0.0], [0.0, 1.0], [1.0, 0.0]],
                "bone_weights": [[[0, 1.0]]] * 3,
                "triangles": [[0, 1, 2]],
                "triangle_materials": [0],
                "materials": ["SourceMaterial"],
            }],
            "excluded_meshes": [],
            "retargeting": {"status": "needs_mapping", "mapping": None},
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)
            source_json = temp / "source.json"
            source_json.write_text(json.dumps(payload), encoding="utf-8")
            auto_output = temp / "auto.json"
            _, auto_scale = converter.retarget_weapon_source_json(
                source_json,
                auto_output,
                bone_mode="auto-root",
                scale_mode="fit-template",
            )
            auto = json.loads(auto_output.read_text(encoding="utf-8"))
            self.assertGreater(auto_scale, 0)
            self.assertEqual(auto["coordinate_space"], "target_blender_rest")
            self.assertEqual(auto["retargeting"]["mapping"][0]["target_index"], 0)
            self.assertTrue(all(
                weight[0] == 0
                for weight_list in auto["meshes"][0]["bone_weights"]
                for weight in weight_list
            ))

            offset_payload = json.loads(json.dumps(payload))
            offset = np.asarray([3.5, -2.0, 4.25])
            offset_payload["meshes"][0]["positions"] = (
                np.asarray(offset_payload["meshes"][0]["positions"], dtype=np.float64)
                + offset
            ).tolist()
            offset_source = temp / "offset_source.json"
            offset_source.write_text(json.dumps(offset_payload), encoding="utf-8")
            bounds_output = temp / "fit_bounds.json"
            _, bounds_scale = converter.retarget_weapon_source_json(
                offset_source,
                bounds_output,
                bone_mode="auto-root",
                scale_mode="fit-bounds",
            )
            bounds_result = json.loads(bounds_output.read_text(encoding="utf-8"))
            fitted_positions = np.asarray(
                bounds_result["meshes"][0]["positions"],
                dtype=np.float64,
            )
            template_positions = np.asarray(
                [
                    point
                    for mesh_positions in converter.decode_mod_positions(
                        template.read_bytes()
                    ).values()
                    for point in mesh_positions
                ],
                dtype=np.float64,
            )
            np.testing.assert_allclose(
                (fitted_positions.min(axis=0) + fitted_positions.max(axis=0)) * 0.5,
                (template_positions.min(axis=0) + template_positions.max(axis=0)) * 0.5,
                atol=1e-10,
            )
            self.assertGreater(bounds_scale, 0)
            self.assertEqual(
                bounds_result["retargeting"]["scale_pivot"],
                "target_bounds_center",
            )

            built_mod = temp / "new_topology.mod"
            mesh_count, vertex_count = converter.build_weapon_mod_from_json(
                auto_output,
                built_mod,
            )
            built_data = built_mod.read_bytes()
            built_info = converter.parse_mod(built_data)
            self.assertEqual(mesh_count, 1)
            self.assertEqual(vertex_count, 3)
            self.assertEqual(built_info["meshes"], 1)
            self.assertEqual(built_info["vertices"], 3)
            self.assertEqual(built_info["indices"], 4)
            self.assertEqual(built_info["bone_table"], target_info["bone_table"])
            self.assertEqual(
                sum(len(points) for points in converter.decode_mod_positions(built_data).values()),
                3,
            )

            expanded_payload = json.loads(auto_output.read_text(encoding="utf-8"))
            expanded_positions = (
                np.asarray(expanded_payload["meshes"][0]["positions"], dtype=np.float64) * 100.0
                + np.asarray([3.0, 100.0, 0.0])
            )
            expanded_payload["meshes"][0]["positions"] = expanded_positions.tolist()
            expanded_json = temp / "expanded_placement.json"
            expanded_json.write_text(json.dumps(expanded_payload), encoding="utf-8")
            expanded_mod = temp / "expanded_placement.mod"
            converter.build_weapon_mod_from_json(expanded_json, expanded_mod)
            expanded_data = expanded_mod.read_bytes()
            expanded_info = converter.parse_mod(expanded_data)
            expanded_decoded = np.asarray(
                converter.decode_mod_positions(expanded_data)["Mesh_000"],
                dtype=np.float64,
            )
            expanded_scales, _ = converter._position_transform(
                expanded_data,
                expanded_info,
            )
            template_scales, _ = converter._position_transform(
                template.read_bytes(),
                target_info,
            )
            self.assertTrue(any(
                expanded_scales[axis] > template_scales[axis] * 1.01
                for axis in range(3)
            ))
            self.assertNotEqual(
                expanded_info["bone_table"][0]["absolute_matrix"],
                target_info["bone_table"][0]["absolute_matrix"],
            )
            np.testing.assert_allclose(
                expanded_decoded,
                expanded_positions,
                rtol=0,
                atol=max(expanded_scales) * 0.51 + 1e-5,
            )

            unsupported_template_data = bytearray(template.read_bytes())
            for mesh in target_info["mesh_table"]:
                record_offset = int(target_info["meshes_offset"]) + int(mesh["id"]) * 48
                struct.pack_into(
                    "<I",
                    unsupported_template_data,
                    record_offset + 20,
                    0xC31F201D,
                )
                data1 = struct.unpack_from("<I", unsupported_template_data, record_offset + 8)[0]
                data1 = (
                    data1 & ~((0x1F << 3) | (0xFF << 16))
                ) | (2 << 3) | (24 << 16)
                struct.pack_into("<I", unsupported_template_data, record_offset + 8, data1)
            unsupported_template = temp / "two_weight_template.mod"
            unsupported_template.write_bytes(unsupported_template_data)
            fallback_payload = json.loads(auto_output.read_text(encoding="utf-8"))
            fallback_payload["template"] = str(unsupported_template)
            fallback_json = temp / "fallback_retargeted.json"
            fallback_json.write_text(json.dumps(fallback_payload), encoding="utf-8")
            fallback_mod = temp / "fallback_writer.mod"
            converter.build_weapon_mod_from_json(fallback_json, fallback_mod)
            fallback_info = converter.parse_mod(fallback_mod.read_bytes())
            self.assertEqual(fallback_info["bone_table"], target_info["bone_table"])
            self.assertTrue(all(
                (mesh["format"], mesh["stride"], mesh["weights"])
                == (0xD877801B, 32, 1)
                for mesh in fallback_info["mesh_table"]
            ))

            multi_weight = json.loads(auto_output.read_text(encoding="utf-8"))
            multi_weight["meshes"][0]["bone_weights"][0] = [[0, 0.5], [1, 0.5]]
            multi_weight_path = temp / "multi_weight.json"
            multi_weight_path.write_text(json.dumps(multi_weight), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "satu influence penuh"):
                converter.build_weapon_mod_from_json(
                    multi_weight_path,
                    temp / "unsupported.mod",
                )

            map_path = temp / "source_map.json"
            converter.create_bone_map_template(source_json, map_path)
            mapping = json.loads(map_path.read_text(encoding="utf-8"))
            mapping["mapping"][0]["target_index"] = 1
            map_path.write_text(json.dumps(mapping), encoding="utf-8")
            manual_output = temp / "manual.json"
            _, manual_scale = converter.retarget_weapon_source_json(
                source_json,
                manual_output,
                bone_mode="manual",
                bone_map_path=map_path,
                scale_mode="factor",
                scale_factor=2.0,
            )
            manual = json.loads(manual_output.read_text(encoding="utf-8"))
            self.assertEqual(manual_scale, 2.0)
            self.assertEqual(manual["retargeting"]["mapping"][0]["target_index"], 1)

    def test_custom_material_textures_reuse_compatible_mrl_slots_and_arc_entries(self):
        template = ROOT / "work" / "002" / "weapon" / "w01" / "one002" / "one002.mod"
        mrl_template = template.with_suffix(".mrl")
        target_info = converter.parse_mod(template.read_bytes())
        archive_mrl_path = "weapon/w01/one002/one002"
        archive_texture_prefix = "weapon/w01/one002"

        with tempfile.TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)
            image_path = temp / "base_color.png"
            Image.new("RGBA", (37, 19), (225, 75, 30, 255)).save(image_path)
            second_image_path = temp / "second_material.png"
            Image.new("RGBA", (17, 21), (35, 155, 230, 255)).save(second_image_path)
            retargeted = temp / "retargeted.json"
            retargeted.write_text(json.dumps({
                "schema_version": 1,
                "coordinate_space": "target_blender_rest",
                "template": str(template),
                "target_skeleton": {"bones": [{}] * int(target_info["bones"])},
                "retargeting": {"status": "ready_for_mod_writer"},
                "meshes": [{
                    "name": "TexturedMesh",
                    "positions": [
                        [0.0, 0.0, 0.0], [0.0, 0.0, 0.2], [0.2, 0.0, 0.0],
                        [0.0, 0.0, 0.0], [0.0, 0.2, 0.0], [0.2, 0.0, 0.0],
                    ],
                    "normals": [[0.0, 0.0, 1.0]] * 6,
                    "uv": [
                        [0.0, 0.0], [0.0, 1.0], [1.0, 0.0],
                        [0.0, 0.0], [0.0, 1.0], [1.0, 0.0],
                    ],
                    "bone_weights": [[[0, 1.0]]] * 6,
                    "triangles": [[0, 1, 2], [3, 4, 5]],
                    "triangle_materials": [0, 1],
                    "materials": ["TexturedMaterial", "SecondMaterial"],
                    "material_textures": [str(image_path), str(second_image_path)],
                }],
            }), encoding="utf-8")

            generated = temp / "generated"
            custom_mod = generated / "one002_custom.mod"
            custom_mrl = generated / "one002_custom.mrl"
            assets_manifest = generated / "one002_custom.assets.json"
            mesh_count, vertex_count, texture_count = converter.build_weapon_assets_from_json(
                retargeted,
                custom_mod,
                mrl_template,
                custom_mrl,
                archive_mrl_path,
                archive_texture_prefix,
                assets_manifest,
                material_index=0,
                mask_mode="keep",
                material_selection="sequential",
                texture_compression="auto",
                texture_max_size=16,
            )

            mod_info = converter.parse_mod(custom_mod.read_bytes())
            mrl_info = converter.parse_mrl(custom_mrl.read_bytes())
            manifest = json.loads(assets_manifest.read_text(encoding="utf-8"))
            self.assertEqual((mesh_count, vertex_count, texture_count), (2, 6, 2))
            self.assertEqual(mod_info["texture_count"], target_info["texture_count"])
            self.assertEqual(
                [mesh["material"] for mesh in mod_info["mesh_table"]],
                [0, 1],
            )
            self.assertEqual(mrl_info["textures"], 4)
            self.assertEqual(manifest["mrl_texture_table_count"], 4)
            self.assertEqual(len(manifest["added_textures"]), 2)
            self.assertEqual(manifest["texture_compression"], "auto")
            self.assertEqual(manifest["texture_max_size"], 16)
            self.assertEqual(
                [item["mrl_albedo_slot"] for item in manifest["material_plan"]],
                [1, 3],
            )
            with self.assertRaisesRegex(ValueError, "slot albedo MRL yang kompatibel"):
                converter._allocate_mrl_albedo_slots(
                    mrl_template.read_bytes(),
                    [b"XfBA_E0__m00_one002_", b"XfBA_E0__m00_one002_env_"],
                    {0: 0, 1: 1},
                    {0: 0, 1: 1},
                )
            mrl_data = custom_mrl.read_bytes()
            self.assertEqual(
                converter.parse_mrl(converter.make_mrl_transparent(mrl_data))["textures"],
                4,
            )
            material_offset = struct.unpack_from("<I", mrl_data, 0x18)[0]
            # Material MOD ke-N menunjuk record MRL lewat hash nama, bukan lewat urutan.
            mod_to_mrl = converter.mod_to_mrl_material_map(
                template.read_bytes(), mrl_template.read_bytes()
            ) or list(range(int(target_info["materials"])))
            for mod_material, expected_texture_slot in ((0, 1), (1, 3)):
                material_index = mod_to_mrl[mod_material]
                material_words = struct.unpack_from(
                    "<15I",
                    mrl_data,
                    material_offset + material_index * 60,
                )
                parameter_offset = material_words[13]
                albedo_selectors = [
                    struct.unpack_from("<III", mrl_data, parameter_offset + index * 12)
                    for index in range(material_words[6] & 0xFFF)
                ]
                self.assertTrue(any(
                    descriptor_type == converter.MRL_WEAPON_ALBEDO_DESCRIPTOR_TYPE
                    and value == expected_texture_slot
                    and record == converter.MRL_WEAPON_ALBEDO_DESCRIPTOR_RECORD
                    for descriptor_type, value, record in albedo_selectors
                ))

            texture_datas = []
            for texture_entry in manifest["added_textures"]:
                texture_data = Path(texture_entry["file"]).read_bytes()
                texture_datas.append(texture_data)
                texture_info = converter.parse_tex(texture_data)
                self.assertIn(
                    (texture_info["width"], texture_info["height"]),
                    ((16, 8), (13, 16)),
                )
                self.assertEqual(texture_info["format"], converter.GU_TEXTURE_FORMAT_IDS["bc1"])
                self.assertEqual(texture_info["mips"], 5)
                self.assertIn(
                    texture_entry["archive_path"].replace("/", "\\"),
                    mrl_info["texture_paths"],
                )

            output_arc = temp / "custom.arc"
            converter.pack_arc(
                ROOT / "work" / "002",
                output_arc,
                replace_entry=archive_mrl_path,
                replacement_mod=custom_mod,
                replace_files=[(archive_mrl_path, custom_mrl)],
                add_files=[
                    (texture_entry["archive_path"], Path(texture_entry["file"]))
                    for texture_entry in manifest["added_textures"]
                ],
            )
            _, packed_entries = converter.read_arc(output_arc)
            packed_tex = {
                str(entry["path"]).replace("\\", "/"): bytes(entry["data"])
                for entry in packed_entries
                if converter.TYPE_EXTENSIONS.get(int(entry["type_hash"])) == ".tex"
            }
            for texture_entry, texture_data in zip(manifest["added_textures"], texture_datas):
                self.assertEqual(packed_tex[texture_entry["archive_path"]], texture_data)
            # Game mencari TEX dengan string persis seperti di MRL: harus berbackslash.
            packed_names = {str(entry["path"]) for entry in packed_entries}
            for texture_entry in manifest["added_textures"]:
                self.assertIn(texture_entry["archive_path"].replace("/", "\\"), packed_names)
            self.assertEqual(
                converter.audit_arc_texture_names(
                    [
                        (str(e["path"]), int(e["type_hash"]), int(e["flags"]), bytes(e["data"]))
                        for e in packed_entries
                    ]
                ),
                [],
            )

            reuse_mod = generated / "one002_reuse_multi.mod"
            reuse_mrl = generated / "one002_reuse_multi.mrl"
            reuse_manifest_path = generated / "one002_reuse_multi.assets.json"
            reuse_counts = converter.build_weapon_assets_from_json(
                retargeted,
                reuse_mod,
                mrl_template,
                reuse_mrl,
                archive_mrl_path,
                archive_texture_prefix,
                reuse_manifest_path,
                material_index=0,
                mask_mode="keep",
                material_selection="sequential",
                texture_compression="auto",
                texture_max_size=16,
                texture_binding="reuse",
            )
            reuse_manifest = json.loads(reuse_manifest_path.read_text(encoding="utf-8"))
            original_mrl_data = mrl_template.read_bytes()
            reuse_mrl_data = reuse_mrl.read_bytes()
            original_mrl_info = converter.parse_mrl(original_mrl_data)
            reuse_mrl_info = converter.parse_mrl(reuse_mrl_data)
            self.assertEqual(reuse_counts, (2, 6, 2))
            self.assertEqual(reuse_mrl_info["textures"], original_mrl_info["textures"])
            self.assertEqual(
                reuse_mrl_info["texture_paths"],
                original_mrl_info["texture_paths"],
            )
            self.assertEqual(reuse_manifest["added_textures"], [])
            self.assertEqual(len(reuse_manifest["replaced_textures"]), 2)
            self.assertEqual(
                [item["mrl_albedo_slot"] for item in reuse_manifest["material_plan"]],
                [1, 3],
            )
            reuse_material_offset = struct.unpack_from("<I", reuse_mrl_data, 0x18)[0]
            reuse_mod_to_mrl = converter.mod_to_mrl_material_map(
                template.read_bytes(), reuse_mrl_data
            ) or list(range(int(target_info["materials"])))
            for mod_material, expected_texture_slot in ((0, 1), (1, 3)):
                material_index = reuse_mod_to_mrl[mod_material]
                material_words = struct.unpack_from(
                    "<15I",
                    reuse_mrl_data,
                    reuse_material_offset + material_index * 60,
                )
                parameter_offset = material_words[13]
                descriptors = [
                    struct.unpack_from(
                        "<III",
                        reuse_mrl_data,
                        parameter_offset + index * 12,
                    )
                    for index in range(material_words[6] & 0xFFF)
                ]
                self.assertTrue(any(
                    descriptor_type == converter.MRL_WEAPON_ALBEDO_DESCRIPTOR_TYPE
                    and value == expected_texture_slot
                    and record == converter.MRL_WEAPON_ALBEDO_DESCRIPTOR_RECORD
                    for descriptor_type, value, record in descriptors
                ))
            for replacement in reuse_manifest["replaced_textures"]:
                replacement_data = Path(replacement["file"]).read_bytes()
                self.assertEqual(
                    converter.parse_tex(replacement_data)["format"],
                    converter.GU_TEXTURE_FORMAT_IDS["bc1"],
                )
                self.assertIn(
                    replacement["archive_path"].replace("/", "\\"),
                    original_mrl_info["texture_paths"],
                )

            reuse_arc = temp / "reuse_multi.arc"
            converter.pack_arc(
                ROOT / "work" / "002",
                reuse_arc,
                replace_entry=archive_mrl_path,
                replacement_mod=reuse_mod,
                replace_files=[
                    (archive_mrl_path, reuse_mrl),
                    *[
                        (item["archive_path"], Path(item["file"]))
                        for item in reuse_manifest["replaced_textures"]
                    ],
                ],
            )
            _, reuse_packed_entries = converter.read_arc(reuse_arc)
            reuse_packed_tex = {
                str(entry["path"]).replace("\\", "/"): bytes(entry["data"])
                for entry in reuse_packed_entries
                if converter.TYPE_EXTENSIONS.get(int(entry["type_hash"])) == ".tex"
            }
            append_added_paths = {
                item["archive_path"] for item in manifest["added_textures"]
            }
            self.assertEqual(
                set(reuse_packed_tex),
                set(packed_tex) - append_added_paths,
            )
            for replacement in reuse_manifest["replaced_textures"]:
                self.assertEqual(
                    reuse_packed_tex[replacement["archive_path"]],
                    Path(replacement["file"]).read_bytes(),
                )

    def test_reuse_template_albedo_path_replaces_tex_without_changing_mrl(self):
        template = ROOT / "work" / "002" / "weapon" / "w01" / "one002" / "one002.mod"
        mrl_template = template.with_suffix(".mrl")
        target_info = converter.parse_mod(template.read_bytes())
        archive_mrl_path = "weapon/w01/one002/one002"
        archive_texture_prefix = "weapon/w01/one002"

        with tempfile.TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)
            image_path = temp / "base_color.png"
            Image.new("RGBA", (32, 24), (210, 45, 80, 255)).save(image_path)
            retargeted = temp / "retargeted.json"
            retargeted.write_text(json.dumps({
                "schema_version": 1,
                "coordinate_space": "target_blender_rest",
                "template": str(template),
                "target_skeleton": {"bones": [{}] * int(target_info["bones"])},
                "retargeting": {"status": "ready_for_mod_writer"},
                "meshes": [{
                    "name": "ReuseTextureMesh",
                    "positions": [[0.0, 0.0, 0.0], [0.0, 0.0, 0.2], [0.2, 0.0, 0.0]],
                    "normals": [[0.0, 0.0, 1.0]] * 3,
                    "uv": [[0.0, 0.0], [0.0, 1.0], [1.0, 0.0]],
                    "bone_weights": [[[0, 1.0]]] * 3,
                    "triangles": [[0, 1, 2]],
                    "triangle_materials": [0],
                    "materials": ["ReuseMaterial"],
                    "material_textures": [str(image_path)],
                }],
            }), encoding="utf-8")

            generated = temp / "generated"
            custom_mod = generated / "one002_reuse.mod"
            custom_mrl = generated / "one002_reuse.mrl"
            assets_manifest = generated / "one002_reuse.assets.json"
            with self.assertRaisesRegex(ValueError, "mask_mode='keep'"):
                converter.build_weapon_assets_from_json(
                    retargeted,
                    custom_mod,
                    mrl_template,
                    custom_mrl,
                    archive_mrl_path,
                    archive_texture_prefix,
                    assets_manifest,
                    material_index=0,
                    material_selection="sequential",
                    texture_binding="reuse",
                )
            mesh_count, vertex_count, texture_count = converter.build_weapon_assets_from_json(
                retargeted,
                custom_mod,
                mrl_template,
                custom_mrl,
                archive_mrl_path,
                archive_texture_prefix,
                assets_manifest,
                material_index=0,
                mask_mode="keep",
                material_selection="sequential",
                texture_binding="reuse",
            )

            manifest = json.loads(assets_manifest.read_text(encoding="utf-8"))
            original_mrl_data = mrl_template.read_bytes()
            updated_mrl_data = custom_mrl.read_bytes()
            original_mrl_info = converter.parse_mrl(original_mrl_data)
            updated_mrl_info = converter.parse_mrl(updated_mrl_data)
            self.assertEqual((mesh_count, vertex_count, texture_count), (1, 3, 1))
            self.assertEqual(updated_mrl_info["textures"], original_mrl_info["textures"])
            self.assertEqual(
                updated_mrl_info["texture_paths"],
                original_mrl_info["texture_paths"],
            )
            self.assertEqual(manifest["texture_binding"], "reuse")
            self.assertEqual(manifest["added_textures"], [])
            self.assertEqual(len(manifest["replaced_textures"]), 1)

            replacement = manifest["replaced_textures"][0]
            original_paths = original_mrl_info["texture_paths"]
            self.assertIn(replacement["archive_path"].replace("/", "\\"), original_paths)
            plan = manifest["material_plan"][0]
            mrl_material_index = plan["mrl_material_index"]
            material_offset = struct.unpack_from("<I", updated_mrl_data, 0x18)[0]
            material_words = struct.unpack_from(
                "<15I",
                updated_mrl_data,
                material_offset + mrl_material_index * 60,
            )
            parameter_offset = material_words[13]
            descriptors = [
                struct.unpack_from(
                    "<III",
                    updated_mrl_data,
                    parameter_offset + index * 12,
                )
                for index in range(material_words[6] & 0xFFF)
            ]
            self.assertTrue(any(
                descriptor_type == converter.MRL_WEAPON_ALBEDO_DESCRIPTOR_TYPE
                and value == plan["mrl_albedo_slot"]
                and record == converter.MRL_WEAPON_ALBEDO_DESCRIPTOR_RECORD
                for descriptor_type, value, record in descriptors
            ))
            replacement_data = Path(replacement["file"]).read_bytes()
            template_albedo_slot = converter.read_mrl_material_states(
                original_mrl_data
            )[mrl_material_index]["albedo_slot"]
            template_albedo_path = original_paths[template_albedo_slot - 1]
            self.assertEqual(
                converter.parse_tex(replacement_data)["format"],
                converter.parse_tex(
                    (
                        ROOT / "work" / "002"
                        / Path(template_albedo_path + ".tex")
                    ).read_bytes()
                )["format"],
            )

            output_arc = temp / "reuse.arc"
            converter.pack_arc(
                ROOT / "work" / "002",
                output_arc,
                replace_entry=archive_mrl_path,
                replacement_mod=custom_mod,
                atlas_builds=[(archive_mrl_path, custom_mod, assets_manifest)],
            )
            _, packed_entries = converter.read_arc(output_arc)
            packed_by_path = {
                (
                    str(entry["path"]).replace("\\", "/"),
                    converter.TYPE_EXTENSIONS[int(entry["type_hash"])],
                ): bytes(entry["data"])
                for entry in packed_entries
            }
            self.assertEqual(
                packed_by_path[(archive_mrl_path, ".mrl")],
                updated_mrl_data,
            )
            self.assertEqual(
                packed_by_path[(replacement["archive_path"], ".tex")],
                replacement_data,
            )

    def test_textures_decode_and_reencode_with_original_format(self):
        texture_paths = sorted((ROOT / "DumpWeaponMod").rglob("*.tex"))
        self.assertEqual(len(texture_paths), 5)
        with tempfile.TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)
            for source in texture_paths:
                with self.subTest(texture=source.name):
                    template = converter.parse_tex(source.read_bytes())
                    image = converter.decode_tex_mip(template)
                    png_path = temp / (source.stem + ".png")
                    Image.fromarray(image, mode="RGBA").save(png_path)
                    encoded = converter.encode_tex_image(png_path, source)
                    round_trip = converter.parse_tex(encoded)
                    result = converter.decode_tex_mip(round_trip)

                    mse = float(np.mean(
                        (result.astype(np.float32) - image.astype(np.float32)) ** 2
                    ))
                    psnr = float("inf") if mse == 0 else 10 * np.log10((255.0 ** 2) / mse)
                    self.assertEqual(result.shape, image.shape)
                    self.assertEqual(round_trip["format"], template["format"])
                    self.assertEqual(round_trip["mips"], template["mips"])
                    self.assertGreater(psnr, 20.0)

    def test_texture_atlas_packs_images_and_resizes_to_limit(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)
            first = temp / "first.png"
            second = temp / "second.png"
            Image.new("RGBA", (2048, 1024), (240, 20, 30, 255)).save(first)
            Image.new("RGBA", (2048, 1024), (10, 40, 230, 255)).save(second)

            atlas, transforms, resized = converter.create_texture_atlas({
                "first": first,
                "second": second,
            })

        self.assertTrue(resized)
        self.assertLessEqual(max(atlas.shape[:2]), 2480)
        self.assertEqual(set(transforms), {"first", "second"})
        first_u, _, first_width, _ = transforms["first"]
        second_u, _, second_width, _ = transforms["second"]
        self.assertTrue(first_u + first_width <= second_u or second_u + second_width <= first_u)
        first_pixel = atlas[
            int((transforms["first"][1] + transforms["first"][3] / 2) * atlas.shape[0]),
            int((transforms["first"][0] + transforms["first"][2] / 2) * atlas.shape[1]),
        ]
        second_pixel = atlas[
            int((transforms["second"][1] + transforms["second"][3] / 2) * atlas.shape[0]),
            int((transforms["second"][0] + transforms["second"][3] / 2) * atlas.shape[1]),
        ]
        self.assertGreater(int(first_pixel[0]), int(first_pixel[2]))
        self.assertGreater(int(second_pixel[2]), int(second_pixel[0]))

    def test_mod_uvs_and_tangents_are_remapped_to_atlas_region(self):
        template = ROOT / "work" / "002" / "weapon" / "w01" / "one002" / "one002.mod"
        target_info = converter.parse_mod(template.read_bytes())
        with tempfile.TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)
            retargeted = temp / "retargeted.json"
            retargeted.write_text(json.dumps({
                "schema_version": 1,
                "coordinate_space": "target_blender_rest",
                "template": str(template),
                "target_skeleton": {"bones": [{}] * int(target_info["bones"])},
                "retargeting": {"status": "ready_for_mod_writer"},
                "meshes": [{
                    "name": "AtlasMesh",
                    "positions": [[0.0, 0.0, 0.0], [0.0, 0.0, 0.2], [0.2, 0.0, 0.0]],
                    "normals": [[0.0, 0.0, 1.0]] * 3,
                    "uv": [[0.0, 0.0], [0.0, 1.0], [1.0, 0.0]],
                    "bone_weights": [[[0, 1.0]]] * 3,
                    "triangles": [[0, 1, 2]],
                    "triangle_materials": [0],
                    "materials": ["AtlasMaterial"],
                    "material_textures": ["atlas_source.png"],
                }],
            }), encoding="utf-8")
            source_mod = temp / "source.mod"
            converter.build_weapon_mod_from_json(retargeted, source_mod)
            original = source_mod.read_bytes()
            remapped = converter.remap_mod_uvs_to_atlas(
                original,
                {0: (0.25, 0.5, 0.5, 0.25)},
            )

        info = converter.parse_mod(remapped)
        mesh = info["mesh_table"][0]
        start = (
            int(info["vertex_buffer_offset"])
            + int(mesh["stream_offset"])
            + int(mesh["vertex_start"]) * int(mesh["stride"])
        )
        uvs = [
            struct.unpack_from("<2e", remapped, start + index * int(mesh["stride"]) + 16)
            for index in range(int(mesh["vertex_count"]))
        ]
        self.assertEqual(info["vertices"], converter.parse_mod(original)["vertices"])
        self.assertEqual(len(remapped), len(original))
        np.testing.assert_allclose(
            np.asarray(uvs),
            np.asarray([[0.25, 0.75], [0.25, 0.5], [0.75, 0.75]]),
            atol=0.001,
        )

    def test_shared_texture_atlas_combines_reuse_builds(self):
        template = ROOT / "work" / "002" / "weapon" / "w01" / "one002" / "one002.mod"
        mrl_template = template.with_suffix(".mrl")
        target_info = converter.parse_mod(template.read_bytes())
        builds = []

        with tempfile.TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)
            atlas_work = temp / "unpacked"
            texture_template = (
                atlas_work / "weapon" / "w01" / "one002" / "one002_BM.tex"
            )
            texture_template.parent.mkdir(parents=True)
            texture_template.write_bytes(
                (ROOT / "work" / "002" / "weapon" / "w01" / "one002" / "one002_BM.tex")
                .read_bytes()
            )

            for index, color in enumerate(((230, 35, 45, 255), (25, 50, 225, 255))):
                image_path = temp / f"source_{index}.png"
                Image.new("RGBA", (24 + index * 3, 18 + index * 2), color).save(image_path)
                retargeted = temp / f"retargeted_{index}.json"
                retargeted.write_text(json.dumps({
                    "schema_version": 1,
                    "coordinate_space": "target_blender_rest",
                    "template": str(template),
                    "target_skeleton": {"bones": [{}] * int(target_info["bones"])},
                    "retargeting": {"status": "ready_for_mod_writer"},
                    "meshes": [{
                        "name": f"AtlasMesh{index}",
                        "positions": [
                            [0.0, 0.0, 0.0], [0.0, 0.0, 0.2], [0.2, 0.0, 0.0]
                        ],
                        "normals": [[0.0, 0.0, 1.0]] * 3,
                        "uv": [[0.0, 0.0], [0.0, 1.0], [1.0, 0.0]],
                        "bone_weights": [[[0, 1.0]]] * 3,
                        "triangles": [[0, 1, 2]],
                        "triangle_materials": [0],
                        "materials": [f"AtlasMaterial{index}"],
                        "material_textures": [str(image_path)],
                    }],
                }), encoding="utf-8")
                output_dir = temp / f"build_{index}"
                custom_mod = output_dir / f"one002_{index}.mod"
                custom_mrl = output_dir / f"one002_{index}.mrl"
                assets_manifest = output_dir / f"one002_{index}.assets.json"
                converter.build_weapon_assets_from_json(
                    retargeted,
                    custom_mod,
                    mrl_template,
                    custom_mrl,
                    "weapon/w01/one002/one002",
                    "weapon/w01/one002",
                    assets_manifest,
                    material_index=0,
                    mask_mode="keep",
                    material_selection="sequential",
                    texture_compression="auto",
                    texture_binding="reuse",
                )
                assets = json.loads(assets_manifest.read_text(encoding="utf-8"))
                assets["archive_mrl_path"] = f"weapon/w01/one002/one002_{index}"
                assets_manifest.write_text(json.dumps(assets), encoding="utf-8")
                builds.append((
                    f"weapon/w01/one002/one002_{index}",
                    custom_mod,
                    assets_manifest,
                ))

            payloads = {}
            sources = {}
            summaries = converter._prepare_shared_texture_atlases(
                atlas_work,
                builds,
                payloads,
                sources,
            )

            self.assertEqual(len(summaries), 1)
            self.assertIn("2 tekstur", summaries[0])
            self.assertIn(
                ("weapon/w01/one002/one002_BM", converter.EXTENSION_TYPES[".tex"]),
                payloads,
            )
            self.assertEqual(
                len([key for key in payloads if key[1] == converter.EXTENSION_TYPES[".mod"]]),
                2,
            )
            atlas_info = converter.parse_tex(payloads[
                ("weapon/w01/one002/one002_BM", converter.EXTENSION_TYPES[".tex"])
            ])
            self.assertLessEqual(max(atlas_info["width"], atlas_info["height"]), 2480)
            for archive_path, source_mod, _ in builds:
                remapped = payloads[(archive_path, converter.EXTENSION_TYPES[".mod"])]
                self.assertEqual(
                    converter.parse_mod(remapped)["vertices"],
                    converter.parse_mod(source_mod.read_bytes())["vertices"],
                )
                self.assertIn((archive_path, converter.EXTENSION_TYPES[".mrl"]), payloads)

    def test_mod_noop_is_byte_identical_and_vertex_edit_only_changes_positions(self):
        for source in sorted((ROOT / "DumpWeaponMod" / "weapon" / "w11" / "sou120").glob("*.mod")):
            with self.subTest(model=source.name):
                original = source.read_bytes()
                positions = converter.decode_mod_positions(original)
                payload = {
                    "schema_version": 1,
                    "coordinate_space": "blender_local_x90",
                    "meshes": positions,
                }
                with tempfile.TemporaryDirectory() as temp_dir:
                    temp = Path(temp_dir)
                    coordinates = temp / "positions.json"
                    unchanged = temp / "unchanged.mod"
                    changed = temp / "changed.mod"
                    coordinates.write_text(json.dumps(payload), encoding="utf-8")
                    converter.patch_mod_positions(source, coordinates, unchanged)
                    self.assertEqual(unchanged.read_bytes(), original)

                    point = positions["Mesh_000"][0]
                    positions["Mesh_000"][0] = [point[0] + 0.1, point[1], point[2]]
                    coordinates.write_text(json.dumps(payload), encoding="utf-8")
                    converter.patch_mod_positions(source, coordinates, changed)
                    modified = changed.read_bytes()

                info = converter.parse_mod(original)
                mesh = info["mesh_table"][0]
                vertex_offset = (
                    int(info["vertex_buffer_offset"])
                    + int(mesh["stream_offset"])
                    + int(mesh["vertex_start"]) * int(mesh["stride"])
                )
                changed_offsets = {
                    index for index, (before, after) in enumerate(zip(original, modified))
                    if before != after
                }
                self.assertTrue(changed_offsets)
                self.assertTrue(changed_offsets.issubset(set(range(vertex_offset, vertex_offset + 6))))
                self.assertEqual(len(modified), len(original))


if __name__ == "__main__":
    unittest.main()
