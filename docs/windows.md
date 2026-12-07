# Windowsで使う（実機未検証）

Windows x64向けの導入スクリプトと互換処理を用意しています。Windows実機でのインストール・推論・ブラウザ操作は未検証です。Macの `.venv` や `.tools` をコピーせず、新しくクローンして環境を用意してください。Windows ARM64、AMD・Intel GPU向けのセットアップは対象外です。

## NVIDIA GPUで使う

Git for Windowsと、CUDA 12.8版PyTorchに対応するNVIDIA GPU・ドライバーが必要です。GPUによって使える精度・必要メモリ・速度は異なります。

PowerShellで実行します。

```powershell
git clone https://github.com/MOKINE10/irodori-Q.git
cd irodori-Q
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\setup_my_tts.ps1 -Device cuda
```

この `ExecutionPolicy` 指定は起動するPowerShellプロセスだけに適用します。スクリプトは公式リリースのuvをチェックサム付きで取得し、プロジェクト内にPython 3.10とCUDA版PyTorchなどの依存環境を用意します。GPUを検出できなければエラーにし、CPUへ自動変更しません。

台本をUTF-8で `script.txt` に保存します。参照音声は任意です。指定された `reference.wav` がなければIrodori-TTS UIと同じ参照なしモードで生成します。声を合わせたい場合は、使用する権利のある参照音声を置いてください。既定の `model_precision: fp16` を使用します。

```powershell
$env:PYTHONUTF8 = '1'
.\.venv\Scripts\python.exe my_tts_batch.py --check
.\.venv\Scripts\python.exe my_tts_batch.py --device cuda --input script.txt
```

モデルは初回生成で取得します。MPSはAppleのGPU向けのため、Windowsでは指定しません。

## CPUで使う場合

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\setup_my_tts.ps1 -Device cpu
```

`my_tts.md` のconfigを **`model_precision: fp32`** に変更してから実行してください。CPU生成は時間がかかります。セットアップは設定を自動変更しません。

```powershell
$env:PYTHONUTF8 = '1'
.\.venv\Scripts\python.exe my_tts_batch.py --device cpu --input script.txt
```

GPU版との切り替えは、必要な `-Device` でセットアップを再実行します。共通参照音声・生成フォルダは保持します。

## 編集ツール

モデルの初回取得を済ませてから実行します。

```powershell
.\.venv\Scripts\python.exe scripts\manage_authoring.py start
.\.venv\Scripts\python.exe scripts\manage_authoring.py status
.\.venv\Scripts\python.exe scripts\manage_authoring.py stop
```

ブラウザで `http://localhost:7862` を開きます。編集ツールのGPU選択は自動で、NVIDIA GPUが使える場合はCUDAを選びます。CPU環境では上記のFP32設定が必要です。

Windowsではファイルの先頭1バイトを `msvcrt` でロックします。バックグラウンドサーバーの停止は、確認済みPIDに対応するローカルの停止要求ファイルを使い、実行中の生成終了を待ちます。Unixシグナルによる強制終了には置き換えません。

自分のPCだけで使う場合は管理サーバーを停止し、以下で起動できます。

```powershell
.\.venv\Scripts\python.exe my_tts_authoring.py --host 127.0.0.1
```

別端末からの利用には同じLANとWindowsファイアウォールの許可が必要です。編集ツールに認証はありません。公開ネットワークでの許可や、インターネットへの編集ポートの直接公開は避けてください。

## Codexから使う場合

`AGENTS.md` のWindows向け読み替えを適用します。Windowsでは `.venv\Scripts\python.exe` を使い、MPSではなくCUDAを指定します。GPUが使えない場合に無断でCPUへ切り替えないルールは共通です。

参考: [uvの公式導入手順](https://docs.astral.sh/uv/getting-started/installation/)、[PythonのWindowsファイルロック](https://docs.python.org/3/library/msvcrt.html)。
