import json
from pathlib import Path
import tempfile
import unittest

import soundfile as sf
from fastapi.testclient import TestClient
from my_tts_authoring import Store, create_app, Conflict, srt_timestamp


class SRTTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name) / '字幕'
        self.folder.mkdir()
        rows = []
        for number in (3, 1, 2):
            filename = f'{number}.wav'
            sf.write(self.folder / filename, [0.] * 100, 16000)
            rows.append(dict(number=number, text=f'台本{number}', generated_text='旧台本', file=filename, status='completed', seconds=999))
        (self.folder / 'manifest.json').write_text(json.dumps(dict(model='test', lines=rows)))
        self.store = Store(self.folder.parent)
        self.addCleanup(self.store.close)
        self.version = self.store.view('字幕')['etag']

    def test_real_duration_numeric_order_and_cumulative_rounding(self):
        text = self.store.export_srt('字幕', self.version)
        self.assertEqual(text, '1\n00:00:00,000 --> 00:00:00,006\n台本1\n\n2\n00:00:00,006 --> 00:00:00,012\n台本2\n\n3\n00:00:00,012 --> 00:00:00,019\n台本3\n\n')

    def test_download_encoding_and_filename(self):
        response = TestClient(create_app(self.store)).get('/api/export/srt', params={'folder':'字幕', 'etag':self.version})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.content.startswith(b'\xef\xbb\xbf'))
        self.assertIn('台本1', response.content.decode('utf-8-sig'))
        self.assertIn('attachment', response.headers['content-disposition'])
        self.assertIn('.srt', response.headers['content-disposition'])

    def test_missing_audio_stale_state_and_generation_are_rejected(self):
        with self.assertRaises(Conflict):
            self.store.export_srt('字幕', 'stale')
        self.store.active.add((str(self.folder.resolve()), 1))
        with self.assertRaises(Conflict):
            self.store.export_srt('字幕', self.version)
        self.store.active.clear()
        (self.folder / '2.wav').unlink()
        with self.assertRaisesRegex(ValueError, '2番の音声がありません'):
            self.store.export_srt('字幕', self.version)

    def test_hour_boundary(self):
        self.assertEqual(srt_timestamp(3661002), '01:01:01,002')

    def test_save_overwrites_subtitle_and_failure_preserves_previous_file(self):
        target = self.folder / 'subtitle.srt'
        target.write_text('old subtitle')
        client = TestClient(create_app(self.store))
        response = client.post('/api/export/srt', headers={'X-TTS-Editor':'1'}, json={'folder':'字幕', 'etag':self.version})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['file'], 'subtitle.srt')
        content = target.read_bytes()
        self.assertTrue(content.startswith(b'\xef\xbb\xbf'))
        self.assertIn('台本1', content.decode('utf-8-sig'))
        (self.folder / '2.wav').unlink()
        response = client.post('/api/export/srt', headers={'X-TTS-Editor':'1'}, json={'folder':'字幕', 'etag':self.version})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(target.read_bytes(), content)
        self.assertEqual(list(self.folder.glob('.subtitle-*.srt')), [])
