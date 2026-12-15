# SPtoMP3

[简体中文](README.md) | [English](README.en.md) | [日本語](README.ja.md)

SPtoMP3 は、曲名、アーティスト、バージョン、再生時間、取得できる録音コード（ISRC）を照合するローカルの単曲ダウンロードツールです。Spotify のリンクでは元の音質を優先します。MP3 への変換も選べます。

> このプロジェクトは開発初期段階です。音楽プラットフォームの変更により、照合やダウンロードが動作しなくなる場合があります。

## 主な機能

- Spotify、NetEase Cloud Music（網易雲音楽）、YouTube Music、および song.link が認識できるリンクに対応
- 曲情報を厳しく照合し、誤った可能性があるバージョンはダウンロードせず停止
- ローカル Web 画面とコマンドラインの両方を提供
- カバー画像、曲情報、複数の MP3 音質設定に対応
- ダウンロード処理はローカルで実行し、音楽ファイルを公開配信するサービスは提供しない

## インストール

Python 3、`ffmpeg`、`ffprobe`、インターネット接続が必要です。

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

`ffmpeg` がインストールされていることを確認します。

```bash
ffmpeg -version
ffprobe -version
```

## 使い方

macOS では `Start-DLDL.command` をダブルクリックし、開いたページに音楽リンクを貼り付けます。終了時は `Stop-DLDL.command` をダブルクリックしてください。

コマンドラインからも使用できます。

```bash
python -m backend.cli "音楽リンク"
```

## 音質と出力形式

- **Spotify の単曲リンク**では 320 kbps の MP3 またはロスレス音源を優先します。見つからない場合は、照合できた音源の実測ビットレートを比較し、高いものを優先して再圧縮せずに保存します。画面には配布元、コーデック、ビットレートを表示します。AAC や Opus などではタグやコンテナが変わる場合があります。複数の候補を一時的にダウンロードすると、時間と通信量が増えます。コーデックが違う場合はビットレートだけで音質を判断できません。
- **高音質の音源だけを保存する場合**は `--native` を指定します。44.1 または 48 kHz の MP3 は全フレームが 320 kbps であることを確認します。FLAC、ALAC、リニア PCM は 16 ビット以上、44.1 kHz 以上が対象です。元のファイルをそのままコピーし、SHA-256 と全編のデコードで検証します。ファイルの仕様だけで制作時の圧縮履歴は判断できません。
- **MP3 が必要な場合**は `--mp3` を指定します。他のサービスでは MP3 が標準です。ビットレートを上げても失われた情報は復元できません。他のサービスでも `--original` で音声の再圧縮を避けられます。

### 音源

Spotify の情報で録音を特定し、許可されたファイルを確認した後、曲名やアーティスト名で [Audius](https://help.audius.co/product/editing-your-release)、[Wikimedia Commons](https://commons.wikimedia.org/)、[Incompetech](https://incompetech.com/music/royalty-free/licenses/)、[Scott Buckley](https://www.scottbuckley.com.au/library/) の公開音源を検索します。個人モードでは [Free To Use](https://freetouse.com/api) の無料曲も対象です。Spotify の単曲リンクでは、NetEase Music の無料ダウンロード権限、アルバム名、全アーティスト名、曲名、再生時間も照合します。試聴権限やカタログの音質表示だけでは対象になりません。[Free To Use の利用条件](https://freetouse.com/license) など、各配布元の許諾条件とクレジット表記を確認してください。市販の曲では高音質音源が公開されていない場合があります。

- **個人ライブラリ**は `SPTOMP3_AUTHORIZED_AUDIO_DIR` で指定したフォルダとサブフォルダだけを対象とし、共有モードとシンボリックリンクは除外します。利用許可のあるファイルの名前に曲名または ISRC を含め、曲名とアーティストのタグを設定してください。再生時間も照合します。ファイルに ISRC がない場合、曲名、アーティスト、アルバムの一致が必要です。
- **利用許可のある音源**は、環境変数 `SPTOMP3_AUTHORIZED_PROVIDER_MANIFEST` でローカルの JSON ファイルを指定して登録できます。`tracks` 配列の各項目に `title`、`artist`、`duration_seconds`、`file_path` または `audio_url` を記入し、`download_authorized` を真偽値の `true` に設定します。`album` と `isrc` は任意です。照合結果が同じローカル音源ではロスレスを優先します。HTTP 直リンクの上限は 1 曲 1 GiB です。転送が途中で切れた場合は制限時間内に一度だけ最初から再試行します。

## ディレクトリ構成

```text
backend/       曲の識別、照合、ダウンロード処理
frontend/      Web 画面
tools/         起動、プレビュー、テスト用ツール
tests/         自動テスト
data/          ローカルキャッシュとログ。GitHub には登録しない
downloads/     ダウンロード結果。GitHub には登録しない
```

テストを実行します。

```bash
python -m pip install -r requirements-dev.txt
python -m unittest discover -s tests
```

## オープンソースライセンス

本プロジェクトは [MIT License](LICENSE) で公開されています。著作権表示とライセンス文を残すことで、コードの利用、変更、再配布ができます。外部ライブラリには、それぞれのライセンスが適用されます。

## 著作権と免責事項

本プロジェクトは、自分が著作権を保有するコンテンツ、許可を得たコンテンツ、または法律上ダウンロードと変換が認められているコンテンツにのみ使用してください。利用者は自ら使用権を確認し、所在地の法律および各プラットフォームの利用規約を守る責任があります。

本プロジェクトは DRM（デジタル著作権保護）を回避せず、Spotify から音声を直接ダウンロードせず、著作権で保護された音楽ファイルを提供または保管しません。本プロジェクトは Spotify、YouTube、YouTube Music、NetEase Cloud Music、SoundCloud、Deezer、song.link、その他の関連プラットフォームとは提携、承認、協力関係にありません。各名称および商標は、それぞれの権利者に帰属します。

本ソフトウェアは「現状のまま」提供され、継続的な利用、結果の正確性、特定目的への適合性は保証されません。作者およびコントリビューターは、本プロジェクトの利用によって生じた損失、アカウント上の問題、著作権紛争、その他の結果について責任を負いません。
