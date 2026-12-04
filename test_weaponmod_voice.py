import struct
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import numpy as np

import mhgu_voice as voice


class WeaponModVoiceTests(unittest.TestCase):
    def test_cli_replaces_one_named_slot_and_preserves_other_entries(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)
            source = temp / "101.arc"
            output = temp / "101_replaced.arc"
            replacement_wav = temp / "replacement.wav"

            original_samples = np.rint(
                np.sin(np.linspace(0, 40, 1600)) * 6000
            ).astype(np.int16)
            coefficients, encoded, sample_count = voice.encode(
                original_samples,
                [[0] * 16],
            )
            original_clip = voice.build_entry(
                coefficients,
                encoded,
                sample_count,
            )
            archive_header = struct.pack("<4sHHI", b"ARC\0", 0x11, 3, 0)
            entries = [
                [
                    "sound\\se\\pl\\wp\\swo\\101\\wav\\swo101_01",
                    voice.WAV_EXT,
                    original_clip,
                ],
                [
                    "sound\\se\\pl\\wp\\swo\\101\\wav\\swo101_02",
                    voice.WAV_EXT,
                    original_clip,
                ],
                ["sound\\se\\pl\\wp\\swo\\101\\meta", 0x12345678, b"metadata"],
            ]
            voice.write_arc(str(source), archive_header, entries)
            source_bytes = source.read_bytes()

            replacement_samples = np.rint(
                np.sin(np.linspace(0, 60, 2400)) * 9000
            ).astype(np.int16)
            voice.save_wav(str(replacement_wav), replacement_samples)
            subprocess.run(
                [
                    sys.executable,
                    str(Path(voice.__file__).resolve()),
                    str(source),
                    str(output),
                    f"swo101_01={replacement_wav}",
                ],
                check=True,
                capture_output=True,
                text=True,
            )

            _, updated_entries = voice.load_arc(str(output))
            updated = {name: (extension, payload) for name, extension, payload in updated_entries}
            self.assertEqual(source.read_bytes(), source_bytes)
            self.assertEqual(
                updated["sound\\se\\pl\\wp\\swo\\101\\wav\\swo101_02"][1],
                original_clip,
            )
            self.assertEqual(
                updated["sound\\se\\pl\\wp\\swo\\101\\meta"],
                (0x12345678, b"metadata"),
            )
            replaced_extension, replaced_clip = updated[
                "sound\\se\\pl\\wp\\swo\\101\\wav\\swo101_01"
            ]
            self.assertEqual(replaced_extension, voice.WAV_EXT)
            self.assertEqual(len(voice.decode(replaced_clip)), len(replacement_samples))


if __name__ == "__main__":
    unittest.main()
