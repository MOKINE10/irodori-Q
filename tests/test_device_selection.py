import unittest
from unittest.mock import patch

from my_tts_batch import select_model_device


class DeviceSelectionTests(unittest.TestCase):
    def test_apple_silicon_auto_prefers_mps(self):
        with patch("my_tts_batch.platform.system", return_value="Darwin"), \
                patch("my_tts_batch.platform.machine", return_value="arm64"), \
                patch("irodori_tts.inference_runtime.resolve_runtime_device", side_effect=lambda d: d), \
                patch("irodori_tts.inference_runtime.default_runtime_device", return_value="cpu") as default:
            self.assertEqual(select_model_device("auto"), "mps")
            default.assert_not_called()

    def test_hidden_mps_does_not_silently_fall_back_to_cpu(self):
        with patch("my_tts_batch.platform.system", return_value="Darwin"), \
                patch("my_tts_batch.platform.machine", return_value="arm64"), \
                patch("irodori_tts.inference_runtime.resolve_runtime_device", side_effect=ValueError("unavailable")) as resolve:
            with self.assertRaisesRegex(RuntimeError, "権限昇格"):
                select_model_device("auto")
            resolve.assert_called_once_with("mps")

    def test_explicit_cpu_and_other_platform_auto_remain_supported(self):
        self.assertEqual(select_model_device("cpu"), "cpu")
        with patch("my_tts_batch.platform.system", return_value="Linux"), \
                patch("irodori_tts.inference_runtime.default_runtime_device", return_value="cpu"):
            self.assertEqual(select_model_device("auto"), "cpu")
