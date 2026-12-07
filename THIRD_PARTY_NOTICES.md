# Third-party components

irodori-Qのコードと追加・変更部分はMIT Licenseで公開します。これはモデル、依存ライブラリ、参照音声、生成音声を一律にMITへ変更するものではありません。

## 同梱するソース

- **Irodori-TTS** — Copyright (c) 2026 Aratako, MIT License。
  元の著作権表示と許諾文はルートの [LICENSE](LICENSE) に保持しています。
  ベース: https://github.com/Aratako/Irodori-TTS/tree/382205679ebc32295b7d1bfb329327d04c8f4eed
  `irodori_tts/inference_runtime.py` などを本ツール向けに変更しています。

## 別途取得する主な依存ライブラリ

以下は主要コンポーネントの案内であり、全推移的依存関係の網羅的な監査ではありません。実際のバージョン・取得元は `uv.lock` を参照し、各配布物に付属するライセンス・NOTICEを優先してください。

| コンポーネント | ライセンス・参照先 |
| --- | --- |
| DACVAE（コード） | [Apache-2.0](https://github.com/facebookresearch/dacvae/blob/main/LICENSE) |
| SilentCipher（固定したSesameAILabs forkのコード） | [MIT](https://github.com/SesameAILabs/silentcipher/blob/d46d7d0893a583d8968ab3a6626e2289faec9152/LICENSE)、Copyright (c) 2024 Sony Research Inc. |
| lameenc（1.8.1） | [LGPL-3.0](https://github.com/chrisstaite/lameenc/blob/master/LICENSE)。内部で使用するLAMEもその配布物の条件に従います。 |

現在の公開物はソースと取得手順であり、これらのライブラリのバイナリやPython実行環境は同梱しません。特に、実行環境をまとめたアプリ・実行ファイル・コンテナを再配布する場合は、LGPL等についてライセンス文、対応ソースの提供方法、ライブラリの差し替え等の要件を別途確認してください。単に依存先をダウンロードさせれば、あらゆる配布上の義務がなくなるという意味ではありません。

## モデルと音声

既定の [Irodori-TTS-v4.1-Small](https://huggingface.co/Aratako/Irodori-TTS-v4.1-Small) はモデルカード上MITです。同カードは追加の倫理的制限として、本人の明示的同意のない声の模倣、誤認や誤情報の拡散を意図する合成音声などを禁止しています。コードのMITとは分けて確認してください。モデルを変更する場合は、変更先とその構成モデルの条件を確認してください。

参照音声・個人の録音・生成音声・モデルの重みは、このリポジトリに同梱しません。参照音声には必要な権利・同意を得たものを使用してください。本コードのMIT Licenseは、第三者の声や台本などの利用許諾を与えません。

確認日: 2026-12-07。これは主要ライセンスの整理であり、あらゆる利用形態の法的適合性を保証するものではありません。
