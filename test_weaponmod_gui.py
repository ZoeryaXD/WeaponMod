import json
from pathlib import Path
import tempfile
import unittest
import wave
import zipfile

from weaponmod_gui import (
    convert_audio_to_wav,
    create_project_zip,
    list_work_projects,
    list_weapon_arc_options,
    load_app_setup,
    load_weapon_catalog,
    read_replacement_audio,
    save_app_setup,
    validate_arc_directory,
    validate_project_name,
)


class WeaponModGuiWorkflowTests(unittest.TestCase):
    def test_replacement_audio_is_converted_to_mono_48khz_pcm_wav(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "replacement.wav"
            destination = root / "generated" / "replacement.wav"
            frames = bytes(
                128 + (index % 32)
                for index in range(441 * 2)
            )
            with wave.open(str(source), "wb") as audio:
                audio.setnchannels(2)
                audio.setsampwidth(1)
                audio.setframerate(22050)
                audio.writeframes(frames)

            converted = convert_audio_to_wav(
                read_replacement_audio(source),
                destination,
            )

            self.assertTrue(converted.is_file())
            with wave.open(str(converted), "rb") as audio:
                self.assertEqual(audio.getnchannels(), 1)
                self.assertEqual(audio.getsampwidth(), 2)
                self.assertEqual(audio.getframerate(), 48000)
                self.assertEqual(audio.getnframes(), 960)

    def test_arc_dropdown_uses_category_catalog_and_arc_folder(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            data_dir = root / "data" / "table" / "weapon"
            arc_dir = root / "arc" / "w07"
            data_dir.mkdir(parents=True)
            arc_dir.mkdir(parents=True)
            (data_dir / "w07.json").write_text(
                json.dumps([
                    {
                        "id": "025",
                        "weapon_type": "Long Sword",
                        "english_name": "Rimeblossom",
                    },
                    {
                        "id": "002",
                        "weapon_type": "Long Sword",
                        "english_name": "Twin Daggers",
                    },
                    {
                        "id": "002",
                        "weapon_type": "Long Sword",
                        "english_name": "Hi Twin Daggers",
                    },
                ]),
                encoding="utf-8",
            )
            (arc_dir / "025.arc").write_bytes(b"arc")
            (arc_dir / "002.arc").write_bytes(b"arc")
            (arc_dir / "025_custom.arc").write_bytes(b"ignored")

            catalog = load_weapon_catalog(root)
            options = list_weapon_arc_options(root / "arc", "w07", catalog)

            self.assertEqual(
                [option[0] for option in options],
                [
                    "002 - Twin Daggers / Hi Twin Daggers",
                    "025 - Rimeblossom",
                ],
            )

    def test_export_zip_has_expected_arc_filename_and_mod_path(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            arc_path = root / "work" / "Excalibur" / "generated" / "025.arc"
            sound_arc_path = (
                root / "work" / "Excalibur" / "generated" / "snd" / "025.arc"
            )
            arc_path.parent.mkdir(parents=True)
            sound_arc_path.parent.mkdir(parents=True)
            arc_path.write_bytes(b"packed-arc")
            sound_arc_path.write_bytes(b"packed-sound-arc")

            output = create_project_zip(
                arc_path,
                root / "finish",
                "Excalibur",
                "w07",
                sound_arc=sound_arc_path,
            )

            self.assertEqual(output.name, "Excalibur.zip")
            with zipfile.ZipFile(output) as package:
                self.assertEqual(set(package.namelist()), {
                    "Excalibur/romfs/nativeNX/arc/weapon/w07/025.arc",
                    "Excalibur/romfs/nativeNX/arc/weapon/w07/snd/025.arc",
                })
                self.assertEqual(
                    package.read("Excalibur/romfs/nativeNX/arc/weapon/w07/025.arc"),
                    b"packed-arc",
                )
                self.assertEqual(
                    package.read(
                        "Excalibur/romfs/nativeNX/arc/weapon/w07/snd/025.arc"
                    ),
                    b"packed-sound-arc",
                )

    def test_project_name_rejects_path_components(self):
        with self.assertRaisesRegex(ValueError, "nama folder"):
            validate_project_name("../outside")

    def test_setup_paths_are_validated_and_persisted_for_next_launch(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            catalog = {
                "w07": {
                    "weapon_type": "Long Sword",
                    "names_by_id": {"025": ["Rimeblossom"]},
                }
            }
            arc_directory = root / "game_arc"
            (arc_directory / "w07").mkdir(parents=True)
            (arc_directory / "w07" / "025.arc").write_bytes(b"arc")
            blender = root / "Blender" / "blender.exe"
            blender.parent.mkdir()
            blender.write_bytes(b"executable")
            setup_path = root / "setup.json"

            saved = save_app_setup(setup_path, arc_directory, blender, catalog)
            loaded = load_app_setup(setup_path, catalog)

            self.assertEqual(loaded, saved)
            self.assertEqual(
                json.loads(setup_path.read_text(encoding="utf-8")),
                {
                    "schema_version": 1,
                    "arc_directory": str(arc_directory.resolve()),
                    "blender_executable": str(blender.resolve()),
                },
            )

    def test_setup_rejects_arc_folder_missing_weapon_categories(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            catalog = {
                "w00": {"weapon_type": "Great Sword", "names_by_id": {}},
                "w07": {"weapon_type": "Long Sword", "names_by_id": {}},
            }
            (root / "w00").mkdir()
            (root / "w00" / "001.arc").write_bytes(b"arc")

            with self.assertRaisesRegex(ValueError, "w07"):
                validate_arc_directory(root, catalog)

    def test_project_list_contains_arc_projects_sorted_by_name(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            work_directory = Path(temp_dir) / "work"
            for name in ("Zulu", "alpha"):
                project = work_directory / name
                project.mkdir(parents=True)
                (project / "_weaponmod_manifest.json").write_text("{}", encoding="utf-8")
            (work_directory / "not-a-project").mkdir()

            projects = list_work_projects(work_directory)

            self.assertEqual([project.name for project in projects], ["alpha", "Zulu"])


if __name__ == "__main__":
    unittest.main()
