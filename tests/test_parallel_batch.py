import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from my_tts_batch import Config, IrodoriBackend, group_script_lines, parse_script, run_batch, load_config


class BatchBackend:
    groups = []
    fail = False

    def __init__(self, config, device):
        pass

    def validate(self, lines):
        pass

    def generate(self, text, path):
        return self.generate_batch([text], [path])[0]

    def generate_batch(self, texts, paths):
        self.groups.append(list(texts))
        for path in paths:
            path.write_bytes(b'audio' * 20)
        if self.fail and len(texts) > 1:
            raise RuntimeError('batch failed')
        return [{'seed': index} for index in range(len(texts))]

    def close(self):
        pass


class ParallelBatchTests(unittest.TestCase):
    def test_config_batch_size_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'ref.wav').write_bytes(b'ref')
            spec = root / 'config.md'
            base = '# config\nmodel: default\nreference: ref.wav\n'
            for size in ('1', '2', '4'):
                spec.write_text(base + 'batch_size: ' + size)
                self.assertEqual(load_config(spec).batch_size, int(size))
            for size in ('0', '5', '2.5', 'auto'):
                spec.write_text(base + 'batch_size: ' + size)
                with self.assertRaisesRegex(ValueError, 'batch_size'):
                    load_config(spec)

    def test_similar_adjacent_lines_are_grouped_without_reordering(self):
        lines = parse_script('短文です\n次の行です\n' + '長' * 81 + '\n最後です')
        groups = list(group_script_lines(lines, 2))
        self.assertEqual([[line.number for line in group] for group in groups], [[1, 2], [3], [4]])
        self.assertEqual([line for group in group_script_lines(lines, 1) for line in group], lines)

    def test_batch_commit_order_and_failure_cleanup(self):
        for fail in (False, True):
            with self.subTest(fail=fail), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                reference = root / 'ref.wav'
                reference.write_bytes(b'reference')
                output = root / 'out'
                BatchBackend.groups = []
                BatchBackend.fail = fail
                lines = parse_script('最初の行\n次の行だ\n最後の行')
                config = Config('test', reference, batch_size=2)
                with contextlib.redirect_stdout(io.StringIO()):
                    if fail:
                        with self.assertRaisesRegex(RuntimeError, '台本1〜2行目'):
                            run_batch(config, lines, output, backend_factory=BatchBackend)
                    else:
                        run_batch(config, lines, output, backend_factory=BatchBackend)
                manifest = json.loads((output / 'manifest.json').read_text())
                self.assertNotIn('reference_file', manifest)
                self.assertFalse((output / 'assets').exists())
                self.assertEqual([row['text'] for row in manifest['lines']], [line.text for line in lines])
                if fail:
                    self.assertEqual([row['status'] for row in manifest['lines']], ['failed', 'failed', 'pending'])
                    self.assertEqual(list(output.glob('*.mp3')), [])
                else:
                    self.assertEqual(BatchBackend.groups, [['最初の行', '次の行だ'], ['最後の行']])
                    self.assertTrue(all((output / line.filename).is_file() for line in lines))
                self.assertEqual(list(output.glob('.my-tts-*.mp3')), [])
                self.assertFalse((output / '.my_tts.lock').exists())

    def test_gpu_oom_retries_individually_and_other_errors_propagate(self):
        backend = object.__new__(IrodoriBackend)
        backend.reference = Path('ref.wav')
        backend.max_seconds = 120
        backend.runtime = Mock()
        backend.generate = Mock(return_value={'seed': 1})
        backend.runtime.synthesize_batch.side_effect = RuntimeError('MPS backend out of memory')
        with patch('torch.backends.mps.is_available', return_value=False), contextlib.redirect_stdout(io.StringIO()):
            result = backend.generate_batch(['one', 'two'], [Path('one.mp3'), Path('two.mp3')])
        self.assertEqual(len(result), 2)
        self.assertEqual(backend.generate.call_count, 2)
        backend.generate_batch(['three', 'four'], [Path('three.mp3'), Path('four.mp3')])
        self.assertEqual(backend.runtime.synthesize_batch.call_count, 1)
        backend.batch_disabled = False
        backend.generate.reset_mock()
        backend.runtime.synthesize_batch.side_effect = RuntimeError('台本に改行を入れてください')
        with self.assertRaisesRegex(RuntimeError, '改行'):
            backend.generate_batch(['one', 'two'], [Path('one.mp3'), Path('two.mp3')])
        backend.generate.assert_not_called()
