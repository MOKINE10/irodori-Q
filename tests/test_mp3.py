import tempfile
import unittest
from pathlib import Path

import soundfile as sf
import torch

from my_tts_batch import save_mp3, validate_mp3_bitrate


class MP3Tests(unittest.TestCase):
    def test_bitrate_controls_real_mp3_size_and_files_are_decodable(self):
        audio = (.2 * torch.sin(torch.arange(48000) * (2 * torch.pi * 440 / 48000)))[None, :]
        with tempfile.TemporaryDirectory() as directory:
            sizes = []
            for bitrate in (192, 320):
                path = Path(directory) / f"{bitrate}.mp3"
                save_mp3(path, audio, 48000, bitrate)
                info = sf.info(path)
                self.assertEqual(info.format, "MP3")
                self.assertEqual(info.channels, 1)
                self.assertAlmostEqual(info.duration, 1, delta=.1)
                sizes.append(path.stat().st_size)
            self.assertGreater(sizes[1], sizes[0] * 1.5)

    def test_invalid_bitrates_are_rejected(self):
        for value in (0, 123, 321, True, "high", 192.5):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_mp3_bitrate(value)

