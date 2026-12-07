from pathlib import Path
import tempfile
import unittest

import torch
from irodori_tts.inference_runtime import resolve_runtime_dtype
from my_tts_batch import Config, load_config, save_mp3


class PrecisionTests(unittest.TestCase):
    def test_fp16_gpu_support_and_cpu_rejection(self):
        for device in ('mps', 'cuda', 'xpu'):
            self.assertEqual(resolve_runtime_dtype(precision='fp16', device=torch.device(device)), torch.float16)
        with self.assertRaisesRegex(ValueError, 'fp32 for CPU'):
            resolve_runtime_dtype(precision='fp16', device=torch.device('cpu'))

    def test_precision_defaults_and_explicit_config(self):
        self.assertEqual(Config('test', Path('ref.wav')).model_precision, 'fp16')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'ref.wav').write_bytes(b'ref')
            spec = root / 'config.md'
            base = '# config\nmodel: default\nreference: ref.wav\n'
            spec.write_text(base)
            self.assertEqual(load_config(spec).model_precision, 'fp16')
            spec.write_text(base + 'model_precision: fp32\n')
            self.assertEqual(load_config(spec).model_precision, 'fp32')
            spec.write_text(base + 'model_precision: invalid\n')
            with self.assertRaisesRegex(ValueError, 'model_precision'):
                load_config(spec)

    def test_nonfinite_audio_is_not_saved(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'audio.mp3'
            with self.assertRaisesRegex(ValueError, 'NaN/Inf'):
                save_mp3(path, torch.tensor([[0., float('nan'), float('inf')]]), 48000, 320)
            self.assertFalse(path.exists())
