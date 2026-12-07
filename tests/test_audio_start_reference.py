from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import torch
from my_tts_batch import Config, trim_audio_start
from my_tts_authoring import Store
from irodori_tts.inference_runtime import SamplingRequest, _reference_latent_key


class AudioStartReferenceTests(unittest.TestCase):
    def test_start_trim_preserves_margin_speech_and_tail(self):
        audio = torch.cat([torch.zeros(1000), torch.ones(1000)*.1, torch.zeros(500)])[None,:]
        trimmed, removed = trim_audio_start(audio, 1000)
        self.assertAlmostEqual(removed, .88)
        self.assertTrue(torch.equal(trimmed, audio[...,880:]))

    def test_silence_and_immediate_speech_are_not_cut(self):
        for audio in [torch.zeros(1,1000), torch.ones(1,1000)*.1, torch.ones(1,1000)*.0001]:
            trimmed, removed = trim_audio_start(audio, 1000)
            self.assertEqual(removed, 0)
            self.assertTrue(torch.equal(trimmed, audio))

    def test_shared_reference_wins_over_project_asset_and_follows_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shared = root/'shared.wav'
            shared.write_bytes(b'first')
            store = Store(root)
            try:
                settings = Config('global-model', shared)
                with patch('my_tts_authoring.load_config', return_value=settings):
                    config = store.config(root, {'model':'test', 'reference_file':'missing/old.wav', 'reference':'old-mac.wav'})
                self.assertEqual(config.reference, shared)
                request = SamplingRequest(text="test")
                before = _reference_latent_key(request, [str(shared)], 30)
                shared.write_bytes(b'replaced reference')
                after = _reference_latent_key(request, [str(shared)], 30)
                self.assertNotEqual(before, after)
            finally:
                store.close()
