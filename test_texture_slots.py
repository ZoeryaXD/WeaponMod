"""Tes mandiri (tanpa file game) untuk slot A, pemilihan material, dan encoder mask."""

from __future__ import annotations

from pathlib import Path
import json
import struct
import tempfile
import zlib
import unittest

import numpy as np
from PIL import Image

import weaponmod_converter as converter


def build_synthetic_mrl(
    materials: list[dict[str, int]],
    texture_names: list[str],
) -> bytes:
    """MRL v0x22 sintetis dengan layout weapon (29 descriptor, parameter 800 byte).

    Tiap material: ``blend`` (state blend penuh), ``alpha`` (hanya transparansi ALPHA),
    ``albedo`` (slot), ``mask`` (slot), ``hash`` (hash nama opsional).
    """
    texture_count = len(texture_names)
    materials_offset = 0x1C + texture_count * converter.MRL_TEXTURE_RECORD_SIZE
    tex_type = converter.EXTENSION_TYPES[".tex"]
    data = bytearray(struct.pack(
        "<4sIIIIII",
        converter.MRL_MAGIC,
        converter.MRL_VERSION,
        len(materials),
        texture_count,
        converter.MRL_GU_SHADER_PACKAGE_HASH,
        0x1C,
        materials_offset,
    ))
    for name in texture_names:
        data += struct.pack("<III", tex_type, 0, 0)
        data += name.encode("ascii").ljust(converter.MRL_TEXTURE_NAME_SIZE, b"\0")
    assert len(data) == materials_offset

    records = bytearray()
    blocks = bytearray()
    parameters_start = materials_offset + len(materials) * 60
    for index, spec in enumerate(materials):
        blend = bool(spec.get("blend"))
        parameter_offset = parameters_start + index * converter.MRL_WEAPON_PARAMETER_SIZE
        words = [0] * 15
        words[0] = 0x5FB0EBE4
        words[1] = spec.get("hash", 0x1000 + index)
        words[2] = converter.MRL_WEAPON_PARAMETER_SIZE
        words[3] = converter.MRL_BLEND_STATE if blend else 0x62B2D186
        words[4] = converter.MRL_BLEND_DEPTH_STATE if blend else 0xB81391B9
        words[5] = 0x108CF1C2
        words[6] = 0x200DC000 | converter.MRL_WEAPON_DESCRIPTOR_COUNT
        words[7] = converter.MRL_BLEND_FLAGS if blend else 0x8D900000
        words[13] = parameter_offset
        records += struct.pack("<15I", *words)

        block = bytearray(converter.MRL_WEAPON_PARAMETER_SIZE)
        descriptors = [
            (0x5F0DCDC1, 0, 0x100 + slot) for slot in range(converter.MRL_WEAPON_DESCRIPTOR_COUNT)
        ]
        descriptors[10] = (
            converter.MRL_WEAPON_ALBEDO_DESCRIPTOR_TYPE,
            spec["albedo"],
            converter.MRL_WEAPON_ALBEDO_DESCRIPTOR_RECORD,
        )
        descriptors[13] = (
            0x572DCDC0,
            converter.MRL_TRANSPARENCY_ALPHA
            if (blend or spec.get("alpha"))
            else converter.MRL_TRANSPARENCY_RECORD,
            converter.MRL_TRANSPARENCY_RECORD,
        )
        descriptors[22] = (
            converter.MRL_WEAPON_MASK_DESCRIPTOR_TYPE,
            spec["mask"],
            converter.MRL_WEAPON_MASK_DESCRIPTOR_RECORD,
        )
        for slot, descriptor in enumerate(descriptors):
            struct.pack_into("<III", block, slot * 12, *descriptor)
        blocks += block
    return bytes(data + records + blocks)


def build_synthetic_tex(path: Path, format_id: int, width: int = 64, height: int = 64) -> None:
    """Template TEX kosong; hanya header (format/flag) yang dipakai encoder."""
    fmt_name, _ = converter.GU_TEXTURE_FORMATS[format_id]
    mips = max(width, height).bit_length()
    layout = converter.tex_layout(width, height, mips, fmt_name)
    data_size = layout[-1][4] + layout[-1][5]
    tier0 = 160 | (2 << 14) | (2 << 28)
    tier1 = mips | (width << 6) | (height << 19)
    header = struct.pack("<4sIIBBH", converter.TEX_MAGIC, tier0, tier1, 1, format_id, 1)
    header += struct.pack("<I", data_size)
    header += struct.pack(f"<{len(layout)}I", *(item[4] for item in layout))
    path.write_bytes(header + bytes(data_size))


def build_synthetic_mod_names(names: list[bytes]) -> bytes:
    """MOD sintetis berisi header + tabel material saja (cukup untuk mod_material_names)."""
    data = bytearray(0x40 + len(names) * converter.MOD_MATERIAL_RECORD_SIZE)
    struct.pack_into("<4shHHHIII", data, 0, converter.MOD_MAGIC, 0xD4, 0, 0, len(names), 0, 0, 0)
    struct.pack_into("<I", data, 0x2C, 0x40)
    for index, name in enumerate(names):
        offset = 0x40 + index * converter.MOD_MATERIAL_RECORD_SIZE
        data[offset:offset + len(name)] = name
    return bytes(data)


def name_hash(name: bytes) -> int:
    return (~zlib.crc32(name)) & 0xFFFFFFFF


BC4, BC3 = 25, 23


class MrlStateTests(unittest.TestCase):
    def setUp(self):
        self.mrl = build_synthetic_mrl(
            [
                {"blend": False, "albedo": 1, "mask": 2},
                {"blend": True, "albedo": 1, "mask": 0},
                {"blend": False, "albedo": 1, "mask": 2},
            ],
            ["a\\base", "a\\mask"],
        )

    def test_reads_slots_and_blend_class(self):
        states = converter.read_mrl_material_states(self.mrl)
        self.assertEqual([state["albedo_slot"] for state in states], [1, 1, 1])
        self.assertEqual([state["mask_slot"] for state in states], [2, 0, 2])
        self.assertEqual([state["is_blend"] for state in states], [False, True, False])

    def test_appends_albedo_and_mask_bindings(self):
        result = converter.append_mrl_textures(
            self.mrl,
            ["a\\new_base", "a\\new_mask"],
            {0: 0, 2: 0},
            {0: 1, 2: 1},
        )
        info = converter.parse_mrl(result)
        self.assertEqual(info["textures"], 4)
        states = converter.read_mrl_material_states(result)
        self.assertEqual([state["albedo_slot"] for state in states], [3, 1, 3])
        self.assertEqual([state["mask_slot"] for state in states], [4, 0, 4])
        # State blend material 1 tidak berubah setelah offset digeser.
        self.assertEqual([state["is_blend"] for state in states], [False, True, False])

    def test_mask_binding_is_optional(self):
        result = converter.append_mrl_textures(self.mrl, ["a\\new_base"], {0: 0})
        states = converter.read_mrl_material_states(result)
        self.assertEqual([state["mask_slot"] for state in states], [2, 0, 2])

    def test_mask_binding_rejects_bad_indices(self):
        with self.assertRaises(ValueError):
            converter.append_mrl_textures(self.mrl, ["a\\x"], {0: 0}, {0: 5})
        with self.assertRaises(ValueError):
            converter.append_mrl_textures(self.mrl, ["a\\x"], {0: 0}, {9: 0})
        with self.assertRaises(ValueError):
            converter.append_mrl_textures(self.mrl, [], {}, {0: 0})


class MaterialSelectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.opaque = root / "opaque.png"
        Image.new("RGBA", (8, 8), (10, 20, 30, 255)).save(self.opaque)
        self.glow = root / "glow.png"
        glow = Image.new("RGBA", (8, 8), (255, 255, 255, 255))
        glow.putpixel((0, 0), (255, 255, 255, 0))
        glow.save(self.glow)
        self.states = converter.read_mrl_material_states(build_synthetic_mrl(
            [
                {"blend": False, "albedo": 1, "mask": 2},
                {"blend": False, "albedo": 1, "mask": 2},
                {"blend": False, "albedo": 1, "mask": 2},
                {"blend": True, "albedo": 1, "mask": 0},
            ],
            ["a\\base", "a\\mask"],
        ))

    def select(self, materials, first=1, classes=None):
        notes, warnings = [], []
        targets = converter._select_template_materials(
            materials, self.states, first, classes or {}, notes, warnings
        )
        return targets, notes, warnings

    def test_alpha_image_goes_to_blend_material(self):
        targets, notes, warnings = self.select([
            {"name": "body", "texture_path": str(self.opaque)},
            {"name": "glow", "texture_path": str(self.glow)},
        ])
        self.assertEqual(targets, [1, 3])
        self.assertEqual([note["class"] for note in notes], ["opaque", "alpha"])
        self.assertEqual([note["target_class"] for note in notes], ["opaque", "blend"])
        self.assertEqual(warnings, [])

    def test_user_class_overrides_alpha_detection(self):
        targets, notes, _ = self.select(
            [
                {"name": "body", "texture_path": str(self.opaque)},
                {"name": "rune", "texture_path": str(self.opaque)},
            ],
            classes={"rune": "blend"},
        )
        self.assertEqual(targets, [1, 3])
        self.assertEqual(notes[1]["class_reason"], "dipilih pengguna")

    def test_opaque_materials_start_at_basis_and_wrap(self):
        materials = [
            {"name": f"m{index}", "texture_path": str(self.opaque)} for index in range(3)
        ]
        targets, _, _ = self.select(materials, first=1)
        self.assertEqual(targets, [1, 2, 0])

    def test_falls_back_with_warning_when_class_is_exhausted(self):
        targets, notes, warnings = self.select(
            [
                {"name": "a", "texture_path": str(self.glow)},
                {"name": "b", "texture_path": str(self.glow)},
            ],
            first=0,
        )
        self.assertEqual(targets, [3, 0])
        self.assertTrue(notes[1]["class_fallback"])
        self.assertEqual(len(warnings), 1)

    def test_render_classes_are_read_from_mrl(self):
        states = converter.read_mrl_material_states(build_synthetic_mrl(
            [
                {"albedo": 1, "mask": 0},
                {"alpha": True, "albedo": 1, "mask": 0},
                {"blend": True, "albedo": 1, "mask": 0},
            ],
            ["a\\base"],
        ))
        self.assertEqual([s["render_class"] for s in states], ["opaque", "alpha", "blend"])
        self.assertEqual([s["is_blend"] for s in states], [False, False, True])

    def mixed_states(self):
        # 0 opaque, 1 opaque, 2 alpha (material basis), 3 alpha, 4 blend
        return converter.read_mrl_material_states(build_synthetic_mrl(
            [
                {"albedo": 1, "mask": 2},
                {"albedo": 1, "mask": 2},
                {"alpha": True, "albedo": 1, "mask": 2},
                {"alpha": True, "albedo": 1, "mask": 2},
                {"blend": True, "albedo": 1, "mask": 0},
            ],
            ["a\\base", "a\\mask"],
        ))

    def test_opaque_source_avoids_alpha_materials_even_when_basis_is_alpha(self):
        # Regresi: badan pedang jatuh ke material alpha-blend milik mesh basis dan tampil
        # putih polos tanpa bayangan di game.
        states = self.mixed_states()
        notes, warnings = [], []
        targets = converter._select_template_materials(
            [
                {"name": "body", "texture_path": str(self.opaque)},
                {"name": "rune", "texture_path": str(self.opaque)},
            ],
            states, 2, {}, notes, warnings,
        )
        self.assertEqual(targets, [0, 1])
        self.assertEqual([note["target_class"] for note in notes], ["opaque", "opaque"])
        self.assertEqual(warnings, [])

    def test_translucent_source_prefers_alpha_over_blend(self):
        notes, warnings = [], []
        targets = converter._select_template_materials(
            [{"name": "glow", "texture_path": str(self.glow)}],
            self.mixed_states(), 0, {}, notes, warnings,
        )
        self.assertEqual(targets, [2])
        self.assertEqual(notes[0]["target_class"], "alpha")

    def test_user_can_force_alpha_class_on_opaque_image(self):
        notes, warnings = [], []
        targets = converter._select_template_materials(
            [{"name": "body", "texture_path": str(self.opaque)}],
            self.mixed_states(), 0, {"body": "alpha"}, notes, warnings,
        )
        self.assertEqual(targets, [2])

    def test_opaque_source_falls_back_with_warning_when_no_opaque_left(self):
        notes, warnings = [], []
        targets = converter._select_template_materials(
            [
                {"name": f"m{i}", "texture_path": str(self.opaque)} for i in range(3)
            ],
            self.mixed_states(), 2, {}, notes, warnings,
        )
        self.assertEqual(targets[:2], [0, 1])
        self.assertEqual(targets[2], 2)
        self.assertEqual(len(warnings), 1)

    def test_a_map_is_only_used_by_xfba_shaders(self):
        self.assertTrue(converter.mod_material_uses_a_map(b"XfBA_E0__m00_swo025_"))
        self.assertTrue(converter.mod_material_uses_a_map(b"XfBA_E0__m00_swo025_am_"))
        self.assertFalse(converter.mod_material_uses_a_map(b"XfB__E_m00_swo025_"))
        self.assertFalse(converter.mod_material_uses_a_map(b"XfB_W__m00_swo025_add_"))
        self.assertFalse(converter.mod_material_uses_a_map(b""))

    def test_too_many_materials_raises(self):
        materials = [
            {"name": f"m{index}", "texture_path": str(self.opaque)} for index in range(5)
        ]
        with self.assertRaises(ValueError):
            self.select(materials)

    def test_plan_without_selector_is_sequential(self):
        mesh = {
            "name": "mesh",
            "materials": ["a", "b"],
            "material_textures": [str(self.opaque), str(self.glow)],
        }
        materials, assignments = converter._source_material_texture_plan([mesh], 2)
        self.assertEqual([item["target_index"] for item in materials], [2, 3])
        self.assertEqual(assignments, [[2, 3]])

    def test_plan_with_selector_uses_returned_targets(self):
        mesh = {
            "name": "mesh",
            "materials": ["a", "b"],
            "material_textures": [str(self.opaque), str(self.glow)],
        }
        materials, assignments = converter._source_material_texture_plan(
            [mesh], 2, target_selector=lambda unique: [1, 3]
        )
        self.assertEqual([item["target_index"] for item in materials], [1, 3])
        self.assertEqual(assignments, [[1, 3]])
        with self.assertRaises(ValueError):
            converter._source_material_texture_plan(
                [mesh], 2, target_selector=lambda unique: [1, 1]
            )

    def test_plan_ignores_material_slots_unused_by_triangles(self):
        mesh = {
            "name": "mesh",
            "materials": ["a", "unused_b", "c", "unused_d"],
            "material_textures": [
                str(self.opaque), str(self.glow), str(self.glow), str(self.opaque),
            ],
            "triangles": [[0, 1, 2], [3, 4, 5]],
            "triangle_materials": [0, 2],
        }
        materials, assignments = converter._source_material_texture_plan(
            [mesh], 0, target_selector=lambda unique: [1, 3]
        )
        self.assertEqual([item["name"] for item in materials], ["a", "c"])
        self.assertEqual([item["target_index"] for item in materials], [1, 3])
        self.assertEqual(assignments, [[1, 0, 3, 0]])


class MaskImageTests(unittest.TestCase):
    def test_find_mask_image_is_case_insensitive(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            base = root / "Sword.png"
            Image.new("RGBA", (4, 4)).save(base)
            self.assertIsNone(converter._find_mask_image(base))
            mask = root / "SWORD_S.PNG"
            Image.new("RGBA", (4, 4)).save(mask)
            found = converter._find_mask_image(base)
            self.assertIsNotNone(found)
            self.assertEqual(found.name.casefold(), "sword_s.png")

    def test_grayscale_encode_uses_luminance_for_single_channel_format(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            template = root / "mask_template.tex"
            build_synthetic_tex(template, BC4)
            red = root / "red.png"
            Image.new("RGBA", (32, 32), (255, 0, 0, 255)).save(red)

            plain = converter.decode_tex_mip(
                converter.parse_tex(converter.encode_tex_image(red, template))
            )
            gray = converter.decode_tex_mip(
                converter.parse_tex(converter.encode_tex_image(red, template, grayscale=True))
            )
            self.assertEqual(int(plain[..., 0].mean()), 255)
            expected = round(0.299 * 255)
            self.assertLessEqual(abs(float(gray[..., 0].mean()) - expected), 2.0)

    def test_encode_rgba_flat_mask_roundtrip_and_header_follow_template(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            template = Path(temp_dir) / "mask_template.tex"
            build_synthetic_tex(template, BC4, width=128, height=256)
            flat = np.full((64, 64, 4), 110, dtype=np.uint8)
            encoded = converter.encode_tex_rgba(flat, template)
            info = converter.parse_tex(encoded)
            self.assertEqual((info["width"], info["height"], info["mips"]), (64, 64, 7))
            self.assertEqual(info["format"], BC4)
            decoded = converter.decode_tex_mip(info)
            self.assertEqual(int(decoded[..., 0].min()), 110)
            self.assertEqual(int(decoded[..., 0].max()), 110)

    def test_encode_rgba_rejects_wrong_shape(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            template = Path(temp_dir) / "t.tex"
            build_synthetic_tex(template, BC3)
            with self.assertRaises(ValueError):
                converter.encode_tex_rgba(np.zeros((4, 4, 3), dtype=np.uint8), template)

    def test_template_mask_level_is_channel_mean(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            template = Path(temp_dir) / "mask.tex"
            build_synthetic_tex(template, BC4)
            flat = np.full((64, 64, 4), 90, dtype=np.uint8)
            template.write_bytes(converter.encode_tex_rgba(flat, template))
            self.assertEqual(converter._template_mask_level(template), 90)
            self.assertEqual(converter._template_mask_level(template.with_name("missing.tex")), 128)


class ModMrlMaterialMapTests(unittest.TestCase):
    """MOD menautkan material ke MRL lewat hash nama; urutan tabelnya bisa berbeda."""

    NAMES = [b"XfB_W__m00_swo025_add_", b"XfB__E_m00_swo025_", b"XfBA_E0__m00_swo025_"]

    def mrl_with_hash_order(self, order):
        return build_synthetic_mrl(
            [
                {"blend": False, "albedo": 1, "mask": 0, "hash": name_hash(self.NAMES[index])}
                for index in order
            ],
            ["a\\base"],
        )

    def test_reads_names(self):
        self.assertEqual(converter.mod_material_names(build_synthetic_mod_names(self.NAMES)), self.NAMES)

    def test_permuted_order_is_resolved_by_hash(self):
        mod = build_synthetic_mod_names(self.NAMES)
        # MRL menyimpan material dengan urutan [nama2, nama0, nama1].
        mapping = converter.mod_to_mrl_material_map(mod, self.mrl_with_hash_order([2, 0, 1]))
        self.assertEqual(mapping, [1, 2, 0])

    def test_identity_when_orders_match(self):
        mod = build_synthetic_mod_names(self.NAMES)
        self.assertEqual(
            converter.mod_to_mrl_material_map(mod, self.mrl_with_hash_order([0, 1, 2])),
            [0, 1, 2],
        )

    def test_unknown_or_duplicate_names_return_none(self):
        mod = build_synthetic_mod_names(self.NAMES)
        other = build_synthetic_mrl(
            [{"blend": False, "albedo": 1, "mask": 0, "hash": 0x1234 + i} for i in range(3)],
            ["a\\base"],
        )
        self.assertIsNone(converter.mod_to_mrl_material_map(mod, other))
        duplicate = build_synthetic_mod_names([self.NAMES[0], self.NAMES[0], self.NAMES[1]])
        self.assertIsNone(
            converter.mod_to_mrl_material_map(duplicate, self.mrl_with_hash_order([0, 1, 2]))
        )


class ArcTextureNameTests(unittest.TestCase):
    """Game mencari TEX dengan string path persis seperti di MRL (backslash)."""

    def make_source(self, root: Path) -> Path:
        source = root / "src"
        (source / "weapon" / "a").mkdir(parents=True)
        build_synthetic_tex(source / "weapon" / "a" / "orig.tex", BC3)
        mrl = build_synthetic_mrl(
            [{"blend": False, "albedo": 1, "mask": 0}],
            ["weapon\\a\\orig", "weapon\\a\\new_tex"],
        )
        (source / "weapon" / "a" / "m.mrl").write_bytes(mrl)
        manifest = {
            "format": "MHGU ARC",
            "version": converter.GU_ARC_VERSION,
            "entries": [
                {
                    "path": "weapon\\a\\orig",
                    "type_hash": converter.EXTENSION_TYPES[".tex"],
                    "flags": 2,
                    "file": "weapon/a/orig.tex",
                },
                {
                    "path": "weapon\\a\\m",
                    "type_hash": converter.EXTENSION_TYPES[".mrl"],
                    "flags": 2,
                    "file": "weapon/a/m.mrl",
                },
            ],
        }
        (source / converter.MANIFEST_NAME).write_text(json.dumps(manifest), encoding="utf-8")
        return source

    def test_arc_entry_name_uses_backslashes(self):
        self.assertEqual(converter.arc_entry_name("weapon/a/b"), "weapon\\a\\b")
        self.assertEqual(converter.arc_entry_name("weapon\\a\\b"), "weapon\\a\\b")

    def test_added_texture_is_stored_with_game_style_name(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = self.make_source(root)
            added = root / "new_tex.tex"
            build_synthetic_tex(added, BC3)
            output = root / "out.arc"
            converter.pack_arc(source, output, add_files=[("weapon/a/new_tex", added)])
            _, entries = converter.read_arc(output)
            names = [entry["path"] for entry in entries]
            self.assertIn("weapon\\a\\new_tex", names)
            self.assertNotIn("weapon/a/new_tex", names)
            self.assertEqual(converter.audit_arc_texture_names(
                [(e["path"], e["type_hash"], e["flags"], e["data"]) for e in entries]
            ), [])

    def test_adding_existing_name_in_other_slash_style_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = self.make_source(root)
            added = root / "dup.tex"
            build_synthetic_tex(added, BC3)
            with self.assertRaises(ValueError):
                converter.pack_arc(
                    source, root / "out.arc", add_files=[("weapon\\a\\orig", added)]
                )

    def test_audit_flags_slash_and_case_near_misses(self):
        tex_type = converter.EXTENSION_TYPES[".tex"]
        mrl_type = converter.EXTENSION_TYPES[".mrl"]
        mrl = build_synthetic_mrl(
            [{"blend": False, "albedo": 1, "mask": 0}], ["weapon\\a\\new_tex"]
        )
        good = [("weapon\\a\\new_tex", tex_type, 2, b""), ("weapon\\a\\m", mrl_type, 2, mrl)]
        self.assertEqual(converter.audit_arc_texture_names(good), [])
        for wrong in ("weapon/a/new_tex", "weapon\\a\\NEW_TEX"):
            bad = [(wrong, tex_type, 2, b""), ("weapon\\a\\m", mrl_type, 2, mrl)]
            self.assertEqual(len(converter.audit_arc_texture_names(bad)), 1, wrong)

    def test_audit_ignores_textures_that_live_in_other_arcs(self):
        mrl_type = converter.EXTENSION_TYPES[".mrl"]
        mrl = build_synthetic_mrl(
            [{"blend": False, "albedo": 1, "mask": 0}], ["weapon\\common\\env"]
        )
        self.assertEqual(
            converter.audit_arc_texture_names([("weapon\\a\\m", mrl_type, 2, mrl)]), []
        )

    def test_pack_rejects_texture_name_that_mrl_cannot_find(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = self.make_source(root)
            added = root / "wrong_case.tex"
            build_synthetic_tex(added, BC3)
            with self.assertRaises(ValueError) as caught:
                converter.pack_arc(
                    source, root / "out.arc", add_files=[("weapon/a/NEW_TEX", added)]
                )
            self.assertIn("tidak cocok", str(caught.exception))


class UvConventionTests(unittest.TestCase):
    """JSON memakai V Blender (dari bawah); MOD memakai V dari atas seperti baris TEX."""

    def test_flip_v(self):
        uv = np.array([[0.25, 0.1], [0.75, 0.9]])
        np.testing.assert_allclose(converter._to_game_uvs(uv), [[0.25, 0.9], [0.75, 0.1]])
        self.assertIs(converter._to_game_uvs(uv, flip_v=False), uv)

    def test_flip_twice_is_identity(self):
        uv = np.array([[0.0, 0.0], [1.0, 0.3], [0.5, 1.7]])
        np.testing.assert_allclose(converter._to_game_uvs(converter._to_game_uvs(uv)), uv)

    def test_flipped_uv_survives_half_float_storage(self):
        for v in (0.0, 0.001, 0.37, 0.5, 0.999, 1.0):
            stored = struct.unpack("<2e", struct.pack("<2e", 0.5, 1.0 - v))[1]
            self.assertAlmostEqual(stored, 1.0 - v, delta=1e-3)

    def test_tangent_direction_is_flip_invariant_but_handedness_follows_uv(self):
        positions = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]])
        normals = np.tile([0.0, 0.0, 1.0], (3, 1))
        uv = np.array([[0.0, 0.0], [1.0, 0.0], [0.0, 1.0]])
        plain = converter._pack_weapon_tangents(positions, normals, uv, [[0, 1, 2]])
        flipped = converter._pack_weapon_tangents(
            positions, normals, converter._to_game_uvs(uv), [[0, 1, 2]]
        )
        np.testing.assert_allclose(plain[:, :3], flipped[:, :3], atol=1e-9)
        np.testing.assert_allclose(plain[:, 3], -flipped[:, 3])


class ChargeAuraMeshTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.texture = Path(self.temp_dir.name) / "blade.png"
        Image.new("RGB", (2, 2), (255, 255, 255)).save(self.texture)

    def tearDown(self):
        self.temp_dir.cleanup()

    def source_mesh(self, textures=None, triangle_materials=None):
        return {
            "name": "blade",
            "positions": [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]],
            "normals": [[0.0, 0.0, 1.0]] * 3,
            "uv": [[0.0, 0.0], [1.0, 0.0], [0.0, 1.0]],
            "bone_weights": [[[0, 1.0]]] * 3,
            "triangles": [[0, 1, 2]],
            "triangle_materials": triangle_materials,
            "materials": ["blade_material"] * len(textures or [self.texture]),
            "material_textures": [
                str(texture) for texture in (textures or [self.texture])
            ],
        }

    def test_duplicates_only_selected_mesh_with_outward_surface_offset(self):
        source = self.source_mesh()
        aura = converter._make_charge_aura_meshes([source], ["blade"])

        self.assertEqual(len(aura), 1)
        self.assertEqual(aura[0]["materials"], [converter.CHARGE_AURA_SOURCE_MATERIAL])
        self.assertEqual(aura[0]["triangle_materials"], [0])
        np.testing.assert_allclose(
            aura[0]["positions"],
            [[0.0, 0.0, converter.CHARGE_AURA_SURFACE_OFFSET],
             [1.0, 0.0, converter.CHARGE_AURA_SURFACE_OFFSET],
             [0.0, 1.0, converter.CHARGE_AURA_SURFACE_OFFSET]],
        )
        displacements = (
            np.asarray(aura[0]["positions"]) - np.asarray(source["positions"])
        )
        self.assertGreater(float(np.linalg.norm(displacements, axis=1).min()), 0.25)
        self.assertEqual(source["positions"][0], [0.0, 0.0, 0.0])

    def test_applies_individual_offsets_to_selected_meshes(self):
        blade = self.source_mesh()
        handle = self.source_mesh()
        handle["name"] = "handle"
        aura = converter._make_charge_aura_meshes(
            [blade, handle],
            ["blade", "handle"],
            {"blade": 0.25, "handle": 1.0},
        )

        self.assertEqual(
            [mesh["positions"][0][2] for mesh in aura],
            [0.25, 1.0],
        )

    def test_rejects_invalid_or_unselected_mesh_offsets(self):
        source = self.source_mesh()
        for offset in (0.0, 0.3, 3.25):
            with self.subTest(offset=offset):
                with self.assertRaisesRegex(ValueError, "offset aura harus"):
                    converter._make_charge_aura_meshes(
                        [source],
                        ["blade"],
                        {"blade": offset},
                    )

        with self.assertRaisesRegex(ValueError, "mesh terpilih"):
            converter._make_charge_aura_meshes(
                [source],
                ["blade"],
                {"other": 0.5},
            )

    def test_reads_uniform_native_aura_occlusion_and_vertex_color(self):
        template_data = bytearray(48)
        color = b"\x6d\x6d\x6d\xff"
        for offset in (0, 24):
            template_data[offset + 11] = 127
            template_data[offset + 20:offset + 24] = color
        mesh = {
            "format": 0xCBF6C01A,
            "stride": 24,
            "weights": 1,
            "vertex_count": 2,
            "stream_offset": 0,
            "vertex_start": 0,
        }

        self.assertEqual(
            converter._charge_aura_template_vertex_attributes(
                bytes(template_data),
                {"vertex_buffer_offset": 0},
                mesh,
            ),
            (127, color),
        )

        template_data[44] = 0x70
        with self.assertRaisesRegex(ValueError, "seragam"):
            converter._charge_aura_template_vertex_attributes(
                bytes(template_data),
                {"vertex_buffer_offset": 0},
                mesh,
            )

        mesh["format"] = 0xD877801B
        with self.assertRaisesRegex(ValueError, "CBF6C01A"):
            converter._charge_aura_template_vertex_attributes(
                bytes(template_data),
                {"vertex_buffer_offset": 0},
                mesh,
            )

    def test_rejects_missing_mesh_and_multiple_aura_textures(self):
        with self.assertRaisesRegex(ValueError, "tidak ditemukan"):
            converter._make_charge_aura_meshes([self.source_mesh()], ["unknown"])

        second_texture = Path(self.temp_dir.name) / "handle.png"
        Image.new("RGB", (2, 2), (0, 0, 0)).save(second_texture)
        source = self.source_mesh(
            [self.texture, second_texture],
            [0, 1],
        )
        source["triangles"] = [[0, 1, 2], [0, 2, 1]]
        with self.assertRaisesRegex(ValueError, "satu Base Color image"):
            converter._make_charge_aura_meshes([source], ["blade"])

    def test_regular_material_selection_skips_reserved_aura_slot(self):
        states = [
            {"render_class": "opaque"},
            {"render_class": "opaque"},
        ]
        targets = converter._select_template_materials(
            [{"name": "blade", "texture_path": None}],
            states,
            0,
            {},
            [],
            [],
            reserved_targets={0},
        )
        self.assertEqual(targets, [1])


class CliParsingTests(unittest.TestCase):
    def test_name_values(self):
        parsed = converter._parse_name_values(["a=b", "c=D:\\x\\y.png"], "--x")
        self.assertEqual(parsed, {"a": "b", "c": "D:\\x\\y.png"})
        with self.assertRaises(ValueError):
            converter._parse_name_values(["tanpa-sama-dengan"], "--x")

    def test_charge_aura_mesh_offset_arguments(self):
        self.assertEqual(
            converter._parse_charge_aura_mesh_offsets(
                ["blade=0.25", "handle=3.0"]
            ),
            {"blade": 0.25, "handle": 3.0},
        )
        with self.assertRaisesRegex(ValueError, "duplikat"):
            converter._parse_charge_aura_mesh_offsets(
                ["blade=0.5", "blade=1.0"]
            )
        with self.assertRaisesRegex(ValueError, "offset aura harus"):
            converter._parse_charge_aura_mesh_offsets(["blade=0.3"])


if __name__ == "__main__":
    unittest.main()
