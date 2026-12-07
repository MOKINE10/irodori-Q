"""Exercise request validation without downloading or loading model weights."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock

import torch

from irodori_tts.inference_runtime import (
    InferenceRuntime,
    RuntimeKey,
    SamplingRequest,
    batch_compatibility_key,
)


class RuntimeLimitTests(unittest.TestCase):
    def runtime(self, *, token_count=8, predicted_frames=700.0):
        runtime = object.__new__(InferenceRuntime)
        runtime.key = RuntimeKey(checkpoint="unused", model_device="cpu")
        runtime.model_device = torch.device("cpu")
        runtime.codec_device = torch.device("cpu")
        runtime.watermarker = SimpleNamespace(ready=False)
        runtime.default_text_max_len = 8
        runtime.default_caption_max_len = 8
        runtime.model_cfg = SimpleNamespace(
            flow_parameterization="rf",
            use_caption_condition=False,
            use_speaker_condition_resolved=False,
            use_duration_predictor=True,
            speaker_patch_size=1,
            latent_patch_size=1,
        )
        ids = torch.zeros((1, 8), dtype=torch.long)
        mask = torch.ones((1, 8), dtype=torch.bool)
        runtime.tokenizer = SimpleNamespace(
            encode=Mock(return_value=torch.zeros(token_count, dtype=torch.long)),
            batch_encode=Mock(return_value=(ids, mask)),
        )
        runtime._load_speaker_embedding_condition = Mock(return_value=(None, None))
        runtime._load_reference_latent = Mock(return_value=(None, None))
        runtime.codec = SimpleNamespace(
            sample_rate=48000, model=SimpleNamespace(hop_length=1920)
        )
        runtime.model = SimpleNamespace(
            duration_predictor=SimpleNamespace(token_out_proj=None),
            encode_conditions=Mock(
                return_value=(torch.zeros((1, 8, 4)), mask, None, None, None, None)
            ),
            predict_duration_log_frames=Mock(
                return_value=torch.log1p(torch.tensor([predicted_frames], dtype=torch.float64))
            ),
        )
        runtime.train_cfg = {}
        return runtime

    def request(self, **kwargs):
        return SamplingRequest(text="テストです。", no_ref=True, **kwargs)

    def prepare(self, runtime, request):
        plan = runtime._plan_request(request, log_fn=lambda _: None)
        runtime._prepare_request_conditions(plan, log_fn=lambda _: None)
        return plan

    def test_long_text_stops_before_truncating_tokenization(self):
        runtime = self.runtime(token_count=9)
        with self.assertRaisesRegex(ValueError, "改行"):
            self.prepare(runtime, self.request(reject_truncation=True))
        runtime.tokenizer.batch_encode.assert_not_called()
        runtime._load_reference_latent.assert_not_called()

    def test_exact_text_limit_is_accepted(self):
        runtime = self.runtime(token_count=8)
        plan = self.prepare(runtime, self.request(reject_truncation=True))
        self.assertEqual(plan.normalized_text, "テストです。")
        self.assertEqual(plan.latent_steps, 700)

    def test_overlong_predicted_audio_stops_before_sampling(self):
        runtime = self.runtime(predicted_frames=775.0)  # 31 seconds, cap is 30.
        with self.assertRaisesRegex(ValueError, "予測音声長.*改行"):
            self.prepare(runtime, self.request(reject_truncation=True))

    def test_two_minute_limit_accepts_audio_longer_than_thirty_seconds(self):
        runtime = self.runtime(predicted_frames=1500.0)  # 60 seconds.
        plan = self.prepare(runtime, self.request(reject_truncation=True, max_seconds=120.0))
        self.assertEqual(plan.latent_steps, 1500)
        self.assertEqual(plan.target_samples, 60 * 48000)

    def test_two_minute_limit_accepts_exact_boundary(self):
        runtime = self.runtime(predicted_frames=3000.0)  # Exactly 120 seconds.
        plan = self.prepare(runtime, self.request(reject_truncation=True, max_seconds=120.0))
        self.assertEqual(plan.latent_steps, 3000)
        self.assertEqual(plan.target_samples, 120 * 48000)

    def test_two_minute_limit_rejects_longer_prediction(self):
        runtime = self.runtime(predicted_frames=3025.0)  # 121 seconds.
        with self.assertRaisesRegex(ValueError, "予測音声長.*120\\.000.*改行"):
            self.prepare(runtime, self.request(reject_truncation=True, max_seconds=120.0))

    def test_manual_duration_cannot_be_silently_shortened(self):
        runtime = self.runtime()
        with self.assertRaisesRegex(ValueError, "指定した音声長.*改行"):
            self.prepare(runtime, self.request(reject_truncation=True, seconds=31.0))

    def test_legacy_requests_keep_duration_clamping(self):
        runtime = self.runtime(token_count=9, predicted_frames=775.0)
        plan = self.prepare(runtime, self.request())
        self.assertEqual(plan.latent_steps, 750)
        runtime.tokenizer.encode.assert_not_called()

    def test_strict_and_legacy_requests_are_not_batched_together(self):
        self.assertNotEqual(
            batch_compatibility_key(self.request()),
            batch_compatibility_key(self.request(reject_truncation=True)),
        )


if __name__ == "__main__":
    unittest.main()
