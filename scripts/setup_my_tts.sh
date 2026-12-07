#!/usr/bin/env bash
# Keep the interpreter, tools, caches, and virtual environment in this project.
set -euo pipefail

project_root="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
cd "$project_root"

if [[ "$(uname -s)" != Darwin ]] || \
   [[ "$(uname -m)" != arm64 && "$(/usr/sbin/sysctl -n hw.optional.arm64 2>/dev/null || true)" != 1 ]]; then
    printf '%s\n' 'このセットアップは Apple Silicon 搭載の macOS 用です。' >&2
    exit 1
fi

if ! command -v git >/dev/null 2>&1 || ! git --version >/dev/null 2>&1; then
    printf '%s\n' \
        '依存ライブラリの取得に必要な Git を実行できません。' \
        'ターミナルで git --version を実行し、表示される環境設定を完了してから再実行してください。' \
        'Xcode のライセンスには自動で同意しません。' >&2
    exit 1
fi

export UV_CACHE_DIR="$project_root/.cache/uv"
export UV_PYTHON_CACHE_DIR="$project_root/.cache/python"
export UV_PYTHON_INSTALL_DIR="$project_root/.tools/python"
export UV_PYTHON_BIN_DIR="$project_root/.tools/bin"
export UV_PROJECT_ENVIRONMENT="$project_root/.venv"
export UV_PYTHON_ARCH=aarch64
export UV_LINK_MODE=copy
export TMPDIR="$project_root/.cache/tmp"
mkdir -p "$project_root/.tools/uv" "$UV_CACHE_DIR" "$UV_PYTHON_CACHE_DIR" \
    "$UV_PYTHON_INSTALL_DIR" "$UV_PYTHON_BIN_DIR" "$TMPDIR"

# Pin the official standalone release; no shell profile or global Python changes.
# https://github.com/astral-sh/uv/releases/tag/0.13.7
uv_version=0.13.7
uv_sha256=81b811b57e4624df7ed3aac148e0359100d9962f3d9dce00aec533dc2e086731
uv_bin="$project_root/.tools/uv/uv"
if [[ ! -x "$uv_bin" ]] || [[ "$("$uv_bin" --version 2>/dev/null || true)" != "uv $uv_version"* ]]; then
    download_dir="$(mktemp -d "$project_root/.tools/uv-download.XXXXXX")"
    trap 'rm -rf -- "$download_dir"' EXIT
    archive="$download_dir/uv-aarch64-apple-darwin.tar.gz"
    printf 'uv %s を取得します。\n' "$uv_version"
    curl --fail --location --retry 3 --proto '=https' --tlsv1.2 \
        "https://github.com/astral-sh/uv/releases/download/$uv_version/uv-aarch64-apple-darwin.tar.gz" \
        --output "$archive"
    printf '%s  %s\n' "$uv_sha256" "$archive" | shasum -a 256 -c -
    tar -xzf "$archive" -C "$download_dir"
    install -m 755 "$download_dir/uv-aarch64-apple-darwin/uv" "$uv_bin"
fi

"$uv_bin" python install 3.10 --no-progress

# Preserve a working arm64 Python 3.10 environment. Never discard an old one.
venv_path="$project_root/.venv"
if [[ -e "$venv_path" || -L "$venv_path" ]]; then
    if [[ ! -L "$venv_path" && -x "$venv_path/bin/python" ]] && \
       "$venv_path/bin/python" -I -B -c \
           'import platform, sys; sys.exit(not (platform.machine() == "arm64" and sys.version_info[:2] == (3, 10) and sys.prefix != sys.base_prefix))' \
           >/dev/null 2>&1; then
        printf '%s\n' '既存の Apple Silicon 用 Python 3.10 仮想環境を使用します。'
    else
        backup_path="$project_root/.venv.backup.$(date +%Y%m%d-%H%M%S).$$"
        if [[ -e "$backup_path" || -L "$backup_path" ]]; then
            printf '退避先が既に存在します: %s\n' "$backup_path" >&2
            exit 1
        fi
        mv "$venv_path" "$backup_path"
        printf '既存の仮想環境を保存しました: %s\n' "$backup_path"
    fi
fi

"$uv_bin" sync --python 3.10 --managed-python --extra cpu --locked --no-progress
"$venv_path/bin/python" -I -B -c \
    'import platform, sys; import torch; print("Python:", sys.version.split()[0], platform.machine()); print("PyTorch:", torch.__version__); print("MPS:", torch.backends.mps.is_available())'
printf '%s\n' 'my_tts の Python 環境を準備しました。'
