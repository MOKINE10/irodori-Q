#!/usr/bin/env python3
"""Export only reviewed source files; never copy local Git history or audio."""
from pathlib import Path
import hashlib
import json
import shutil

ROOT = Path(__file__).resolve().parents[1]
FILES = (
    '.gitignore', '.python-version', 'LICENSE', 'README.md', 'README.irodori.md',
    'THIRD_PARTY_NOTICES.md',
    'pyproject.toml', 'uv.lock', 'requirements.txt', 'AGENTS.md',
    'my_tts.md', 'my_tts_authoring.md', 'my_tts_batch.py', 'my_tts_authoring.py',
    'authoring_ui.html', 'authoring_ui.js', 'reference_script.txt',
    'infer.py', 'train.py', 'gradio_app.py', 'gradio_app_voicedesign.py',
    'prepare_manifest.py', 'quantize_checkpoint.py', 'convert_checkpoint_to_safetensors.py',
    'docs/meanflow.md', 'docs/parameters.md', 'docs/my_tts_usage.md',
    'docs/my_tts_authoring_usage.md', 'scripts/setup_my_tts.sh',
    'scripts/manage_authoring.py', 'scripts/prepare_public_release.py',
    'scripts/setup_my_tts.ps1', 'docs/windows.md', 'docs/agents.md',
)
PATTERNS = ('irodori_tts/*.py', 'configs/*.yaml', 'tests/test_*.py')


def main():
    destination = ROOT / 'public-release'
    if destination.exists():
        raise SystemExit('public-release already exists; choose a new export after reviewing it.')
    files = {ROOT / name for name in FILES}
    for pattern in PATTERNS:
        files.update(ROOT.glob(pattern))
    forbidden = ('/Volumes/', '/Users/')
    records = []
    # Validate everything before creating an export.
    for path in sorted(files):
        if path.is_symlink() or not path.is_file():
            raise SystemExit(f'Expected regular source file: {path.relative_to(ROOT)}')
        contents = path.read_bytes()
        text = contents.decode('utf-8')
        if path.name != 'prepare_public_release.py' and any(item in text for item in forbidden):
            raise SystemExit(f'Review personal path/address in: {path.relative_to(ROOT)}')
        records.append({'path': path.relative_to(ROOT).as_posix(),
                        'sha256': hashlib.sha256(contents).hexdigest()})
    for record in records:
        target = destination / record['path']
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / record['path'], target)
    (destination / 'PUBLIC_RELEASE.json').write_text(
        json.dumps({'files': records, 'audio_included': False, 'git_history_included': False},
                   ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(f'Exported {len(records)} source files to {destination}')


if __name__ == '__main__':
    main()
