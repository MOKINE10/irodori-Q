# irodori-Q

Irodori-TTSに台本を連続して読ませるシステムとして、`irodori-Q` と名付けました。

[Irodori-TTS](https://github.com/Aratako/Irodori-TTS) を使い、台本の各行から音声を生成し、ブラウザで試聴・編集するツールです。Apple Silicon Macで動作確認し、Windows x64向けの導入スクリプトと互換処理も用意しています（Windows実機未検証）。

Irodori-TTSを拡張したプロジェクトです。元の説明は [README.irodori.md](README.irodori.md) に残しています。

## 主な機能

- UTF-8台本を改行ごとに生成。空行を飛ばし、番号付きMP3と一覧データを保存
- MPS・FP16、単一モデルで最大2行ずつ生成。経過時間・完了件数・残り時間の目安を表示
- ブラウザで台本を編集・再生成。旧音声はプロジェクト内の `trash` に退避
- 各行の再生・途中からの連続再生、新規生成の試聴・追加・ダウンロード
- 並べ替えモードで削除・番号とファイル名の更新
- 音声の長さに合わせた `subtitle.srt` の書き出し
- 同じLAN上のMac・iPhoneからブラウザで操作

## セットアップ

以下はApple Silicon搭載のmacOS用の手順です。M1・16GBで動作確認しています。Windowsは [Windows向け手順](docs/windows.md) を参照してください。

```bash
git clone https://github.com/MOKINE10/irodori-Q.git
cd irodori-Q
bash scripts/setup_my_tts.sh
```

Python・uv・依存ライブラリはプロジェクト内に配置します。インターネット接続と利用可能なGit、数GB以上の空き容量が必要です。

**参照音声は付属しません。** `reference.wav`（configの `reference` で指定したファイル）がない場合は、Irodori-TTS UIと同じ参照なしモード（`no_ref=True`）で生成します。固定の話者を指定する機能ではないため、生成ごと・行ごとに声質が変わる可能性があります。声を合わせたい場合は、使用する権利を持つ音声を `reference.wav` としてルートに置いてください。録音用の汎用台本は [reference_script.txt](reference_script.txt) にあります。参照先は [my_tts.md](my_tts.md) の `reference` で変更できます。存在する音声ファイルが壊れている場合はエラーにし、参照なしへ自動変更しません。

```bash
./.venv/bin/python my_tts_batch.py --check
```

## 台本から生成

以下のコマンドはMac用です。Windowsでは `.venv\Scripts\python.exe` と `--device cuda` を使用します。CPUを選ぶ場合はFP32設定が必要です。

台本本文を `script.txt` などのUTF-8ファイルに保存します。1行につき1音声を生成し、空行は飛ばします。

```bash
./.venv/bin/python my_tts_batch.py --device mps --input script.txt
```

初回生成時にモデルを取得します。結果は `output/YYYYMMDD_HHMMSS/` に、`1_台本の先頭20文字.mp3` と `manifest.json` で保存します。長い行が生成上限に達した場合は停止するため、台本に改行を入れてください。

既定は上限120秒・MP3 320kbps・バッチサイズ2・MPS FP16です。音声デコードはCPU FP32を使います。MP3は非可逆圧縮で、CDと同一のデータではありません。先頭無音は検出して余白を残します。設定の詳細は [利用ガイド](docs/my_tts_usage.md) を参照してください。

## AIエージェントから使う（任意）

音声生成・編集の本体はAIエージェントから独立したローカルのPythonプログラムです。OpenAI APIやChatGPTへの接続は必要ありません。エージェント側のサービス利用・契約は別途必要になる場合があります。

Codexからは、このフォルダを開いて次のように入力できます。[AGENTS.md](AGENTS.md) の手順で編集サーバーも起動します。

```text
読み上げ開始

こんにちは。
今日はよい天気ですね。
```

CLIのテキストファイルには起動フレーズを含めません。

ほかのエージェントでも、実行するPC上のファイルを読み書きし、Pythonコマンドを実行・追跡できれば同じCLIを呼び出せる構造です。ただし、Codex以外での連携は未検証です。`AGENTS.md` の自動読み込みを前提にせず、エージェントへ明示的に手順を読ませてください。通常のチャットへの台本貼り付けだけでは、このPC上の生成処理は始まりません。設定例と必要な権限は [エージェント連携ガイド](docs/agents.md) を参照してください。

AIを使わない場合は、上記のCLIでバッチ生成し、下記の編集UIで試聴・編集・再生成できます。

## ブラウザで編集

最初のモデル取得をバッチ生成で済ませてから起動してください。編集サーバーはオフライン設定でモデルを読み込みます。

```bash
./.venv/bin/python scripts/manage_authoring.py start
```

このMacで `http://localhost:7862` を開き、出力フォルダを選択します。再生成は常に現在の共通参照音声を使うため、参照音声を差し替えると次の生成から声も変わります。

管理コマンドは家庭内LANにも待ち受けます。**認証機能はありません。信頼できるLAN・VPNで使い、編集ポートをインターネットへ直接公開しないでください。** Mac内だけで使う場合は、管理サーバーを停止してから以下で起動できます。

```bash
./.venv/bin/python scripts/manage_authoring.py stop
./.venv/bin/python my_tts_authoring.py --host 127.0.0.1
```

管理サーバーの確認・停止:

```bash
./.venv/bin/python scripts/manage_authoring.py status
./.venv/bin/python scripts/manage_authoring.py stop
```

詳細は [編集ツール利用ガイド](docs/my_tts_authoring_usage.md) を参照してください。

## 開発・公開データ

```bash
./.venv/bin/python -m unittest discover -s tests -q
```

テストには一時的な合成音声とモックを使い、個人の参照音声やモデル取得を必要としません。実機のGPU推論品質・速度は別途確認してください。

録音・参照音声・生成音声・個人の台本・接続先情報・モデル・キャッシュ・実行環境は公開対象に含めません。公開用書き出しは `scripts/prepare_public_release.py` の許可リストで制限します。

## ライセンス・謝辞

コードは [MIT License](LICENSE)。Irodori-TTSの著作権表示を保持し、irodori-Qの追加・変更部分もMITで公開します。本リポジトリにはIrodori-TTSのソースと本ツールの変更を含みます。ベースのコミットは `382205679ebc32295b7d1bfb329327d04c8f4eed` です。

モデル・依存ライブラリにはそれぞれの利用条件が適用され、すべてがMITになるわけではありません。[主な第三者コンポーネントの案内](THIRD_PARTY_NOTICES.md) を参照してください。モデルはMIT表記に加え、本人の明示的同意のない声の模倣や、誤認を意図した合成音声などを禁じる倫理的制限を [モデルカード](https://huggingface.co/Aratako/Irodori-TTS-v4.1-Small) に記載しています。モデルの重みは同梱しません。
