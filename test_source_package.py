from pathlib import Path
import stat
import tempfile
import unittest
import zipfile

from source_package import extract_model_package


class SourcePackageTests(unittest.TestCase):
    def test_extracts_one_model_and_multiple_relative_textures(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)
            archive = temp / "weapon source.zip"
            with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as package:
                package.writestr("./", "")
                package.writestr("./weapon/model.glb", b"glb-data")
                package.writestr("./weapon/textures/albedo.png", b"albedo")
                package.writestr("./weapon/textures/detail.tga", b"detail")

            model = extract_model_package(archive, temp / "project" / "source_packages")

            self.assertEqual(model.name, "model.glb")
            self.assertEqual(model.read_bytes(), b"glb-data")
            self.assertEqual(
                (model.parent / "textures" / "albedo.png").read_bytes(),
                b"albedo",
            )
            self.assertEqual(
                (model.parent / "textures" / "detail.tga").read_bytes(),
                b"detail",
            )
            self.assertEqual(
                extract_model_package(
                    archive,
                    temp / "project" / "source_packages",
                ),
                model,
            )

    def test_extracts_blend_model_package(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)
            archive = temp / "weapon source.zip"
            with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as package:
                package.writestr("project/weapon.blend", b"blend-data")
                package.writestr("project/textures/albedo.png", b"albedo")

            model = extract_model_package(archive, temp / "project" / "source_packages")

            self.assertEqual(model.suffix, ".blend")
            self.assertEqual(model.read_bytes(), b"blend-data")
            self.assertTrue((model.parent / "textures" / "albedo.png").is_file())

    def test_rejects_multiple_model_files(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)
            archive = temp / "ambiguous.zip"
            with zipfile.ZipFile(archive, "w") as package:
                package.writestr("first.fbx", b"first")
                package.writestr("second.pmx", b"second")

            with self.assertRaisesRegex(ValueError, "tepat satu model"):
                extract_model_package(archive, temp / "extracted")

    def test_rejects_path_traversal_without_writing_outside_destination(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)
            archive = temp / "unsafe.zip"
            with zipfile.ZipFile(archive, "w") as package:
                package.writestr("model.fbx", b"model")
                package.writestr("../outside.png", b"outside")

            destination = temp / "extracted"
            with self.assertRaisesRegex(ValueError, "Path ZIP tidak aman"):
                extract_model_package(archive, destination)

            self.assertFalse((temp / "outside.png").exists())
            self.assertEqual(list(destination.iterdir()), [])

    def test_rejects_symlink_entries(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)
            archive = temp / "symlink.zip"
            link = zipfile.ZipInfo("model.fbx")
            link.external_attr = (stat.S_IFLNK | 0o777) << 16
            with zipfile.ZipFile(archive, "w") as package:
                package.writestr(link, "target.fbx")

            with self.assertRaisesRegex(ValueError, "Tipe entry ZIP tidak didukung"):
                extract_model_package(archive, temp / "extracted")


if __name__ == "__main__":
    unittest.main()
