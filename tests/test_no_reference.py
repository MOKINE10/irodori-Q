import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from my_tts_batch import IrodoriBackend, load_config


class NoReferenceTests(unittest.TestCase):
    def test_missing_reference_selects_no_reference_and_new_file_is_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec = root / 'my_tts.md'
            spec.write_text('## config\nmodel: default\nreference: reference.wav\n', encoding='utf-8')
            self.assertIsNone(load_config(spec).reference)
            reference = root / 'reference.wav'
            reference.write_bytes(b'present')
            self.assertEqual(load_config(spec).reference, reference.resolve())

    def test_directory_is_not_silently_treated_as_missing_audio(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'reference.wav').mkdir()
            spec = root / 'my_tts.md'
            spec.write_text('## config\nmodel: default\nreference: reference.wav\n', encoding='utf-8')
            with self.assertRaises(ValueError):
                load_config(spec)

    def test_single_and_batch_use_ui_no_ref_flag(self):
        backend = IrodoriBackend.__new__(IrodoriBackend)
        backend.reference = None
        backend.max_seconds = 120
        backend.runtime = Mock()
        backend.save_result = Mock(return_value={})
        backend.generate('一行目', Path('unused.mp3'))
        request = backend.runtime.synthesize.call_args.args[0]
        self.assertTrue(request.no_ref)
        self.assertIsNone(request.ref_wav)
        backend.runtime.synthesize_batch.return_value = [Mock(), Mock()]
        backend.generate_batch(['一行目', '二行目'], [Path('unused1.mp3'), Path('unused2.mp3')])
        for request in backend.runtime.synthesize_batch.call_args.args[0]:
            self.assertTrue(request.no_ref)
            self.assertIsNone(request.ref_wav)


if __name__ == '__main__':
    unittest.main()
