# セットアップ手順（VSCode + Python）

`main_sotuken.py`（アナログメーター角度検出・数値変換プログラム）を動かすために必要な
ライブラリ・Ollama・Qwen3-VLモデルのインストール方法をまとめたものです。
Windows環境を前提としています。

## 前提条件

- Python 3.11系（2026-10-21にチームで3.8から3.11へ統一。Anacondaは使わない）
- VSCode + Python拡張機能がインストール済み
- インターネット接続（モデルダウンロードに数GB必要）

---

## 0. リポジトリをclone する

```powershell
git clone https://github.com/H3Y-dev/sotuken.git
cd sotuken
```

`venv`フォルダは`.gitignore`で除外されており、cloneした直後は**存在しません。**
次のステップで新規に作成してください（「他の人が作ったvenvが見当たらない」は
正常な状態です。gitはvenv自体をリポジトリに含めない設計になっています）。

---

## 1. Python仮想環境（venv）のセットアップ

**先にPython 3.11系が入っているか確認してください。** PCに複数のPythonバージョンが
入っていることがあり、`python`コマンドが3.11以外（3.8や3.14等）を指してしまう場合が
あります。`requirements.txt`は`numpy==1.24.4`を固定しているため、**3.12以上では
インストールできません。** 必ず3.11を使ってください。

```powershell
# インストール済みのPythonバージョン一覧を確認
py -0p
```

一覧に`3.11`が無い場合は、[python.org](https://www.python.org/downloads/windows/)から
Python 3.11系の「Windows installer (64-bit)」を入れてください。**Anacondaの3.11は使わないでください**
（Anacondaのpythonは`sqlite3`の読み込みに失敗することがあります。2026-10-21までの
3.8環境で実際に起きました）。

```powershell
# プロジェクトフォルダ（sotuken）の直下で実行
# "python" ではなく "py -3.11" を使い、バージョンを明示的に指定する
py -3.11 -m venv venv
```

> [!note] 3.8で作った古い`venv`がある場合
> 古い`venv`フォルダを削除してから上のコマンドで作り直し、次の章の
> `pip install -r requirements.txt`をやり直してください。`venv`はgitの管理外なので、
> 消してもリポジトリには影響しません。

`venv`フォルダがこのプロジェクト専用に新しく作られます。他のプロジェクトの
venvと混ざることはありません。作成後、念のためバージョンを確認してください。

```powershell
.\venv\Scripts\python.exe --version
# Python 3.11.x と表示されればOK
.\venv\Scripts\python.exe -c "import sqlite3; print(sqlite3.sqlite_version)"
# バージョン番号が表示されればOK
```

### VSCodeでこのvenvを使うように設定する

1. VSCodeでコマンドパレットを開く（`Ctrl+Shift+P`）
2. `Python: Select Interpreter` を選択
3. `.\venv\Scripts\python.exe` を選択
   （一覧に出てこない場合は「Enter interpreter path...」から直接パスを指定）

以降、ターミナルやデバッグ実行がこのvenv上のPythonを使うようになります。

---

## 2. 必要なPythonライブラリのインストール

`requirements.txt`にまとまっているので、venvを有効化してからインストールします。

```powershell
# venvを有効化（PowerShellの場合）
.\venv\Scripts\Activate.ps1

# 先にpipを新しくする。venvを作った直後のpipは古く(20.2.3)、
# requirements.txtの日本語コメントをcp932で読もうとして
# UnicodeDecodeError で失敗することがある
python -m pip install --upgrade pip

# ライブラリをインストール
python -m pip install -r requirements.txt
```

> [!note] opencvのバージョンについて（2026-09-08、手動手順は不要になりました）
> `rapidocr` が `opencv-python` をバージョン指定なしで依存に持つため、放っておくと
> **opencv-python 5系が後から入って `cv2` の中身が上書きされます。**
> その状態では `HoughLinesP` の戻り値の形が変わり、`meter_reader.detect_needle` が
> `TypeError: cannot unpack non-iterable numpy.int32` で落ちます。
>
> 以前はここに `opencv-python` をアンインストールする手順を書いていましたが、
> **`requirements.txt` に `opencv-python==4.10.0.84` のピンを追加したので不要になりました。**
> `pip install -r requirements.txt` だけで正しい版に固定されます。
>
> インストール後、次で確認できます。**`4.10.0` と出れば正常です。**
> ```powershell
> .\venv\Scripts\python.exe -c "import cv2; print(cv2.__version__)"
> ```
> `5.0.0` と出た場合は、ピンが入る前の古い `requirements.txt` を使っています。
> `git pull` してから入れ直してください。

> [!warning]
> `opencv-python`と`opencv-contrib-python`は同じ`cv2`という名前を提供する別パッケージで、
> **両方入っていると片方の中身で上書きされ、原因不明のエラー（`cannot unpack non-iterable
> numpy.int32 object`等）が出ます。** 上記2行を忘れると、`python -m unittest discover -s tests`
> がエラーになります。心当たりのないエラーが出たら、まず`pip list`で両方入っていないか確認してください。

`requirements.txt`の内容：

| パッケージ | 用途 |
|---|---|
| opencv-contrib-python | 画像処理全般（目盛り線検出、中心検出など） |
| numpy | 数値計算（中心推定の円フィッティング等も含む） |
| pillow | 画像の読み込み・GUI表示 |
| rapidocr, onnxruntime | 盤面の数字のOCR読み取り |
| ollama | VLM（Qwen3-VL）と通信するためのクライアント |
| streamlit, pandas | T6一元管理システムのWeb UI（`app.py`） |

> [!note] streamlit / pandas のバージョンについて
> `streamlit==1.40.1` / `pandas==2.0.3` は、もともと **Python 3.8に対応する最終版**として固定したものです。
> 2026-10-21に、Python 3.11でもこのまま入り、テスト215件と`app.py`の起動が通ることを確認しました。
> 上げる場合は`numpy==1.24.4`との組み合わせを確かめてからにしてください。
> 既存の`numpy==1.24.4` / `pillow==10.4.0`と衝突しないことは確認済みです。
>
> `app.py`（T6のWeb UI）を使わない場合、この2つは無くても
> `main_sotuken.py`の動作には影響しません。

### Web UI（`app.py`）の起動

**推奨される起動方法（スマホ画像受信口も同時に待受開始）**:
```powershell
.\venv\Scripts\python.exe run_pc.py
```
ブラウザを開かなくてもスマホからの画像受信口（ポート8765）が直ちに立ち上がります。
続けて同じプロセスでStreamlitのWeb UIが起動し、ブラウザが開きます（開かない場合は `http://localhost:8501`）。停止は `Ctrl+C`。

従来の方法でも起動できます（この場合、受信口はブラウザでページを開いたときに起動します）:
```powershell
.\venv\Scripts\python.exe -m streamlit run app.py
```

> [!important] 初回起動でメールアドレスの入力を求められたら
> Streamlitは初回に `Email:` と聞いてきて、**入力待ちのまま止まります。**
> 起動しないように見えるので、先に次のファイルを作っておいてください。
>
> **`C:\Users\<ユーザー名>\.streamlit\credentials.toml`**
>
> ```toml
> [general]
> email = ""
> ```
>
> **リポジトリ内の `.streamlit/` に置いても効きません。** Streamlitは
> `credentials.toml` だけはホームディレクトリのものしか読まないためです
> （`config.toml` はリポジトリ内のものが効くので、配色の設定はそちらに入っています）。
> 空のままでよく、Streamlitへ何も送信されません。

画面の配色は `.streamlit/config.toml`、細かい見た目は `ui_style.css` にあります。

### 通しの流れを試す（フォルダ監視での自動取り込み）

`manager/watch_inbox.py` は、監視フォルダ（デフォルトは `incoming/`）に置かれた画像を自動で
検出し、パイプラインによる読み取りとDB保存まで一気に行うスクリプトです。
撮影→送出→取り込み→読み取り→保存→一覧の通しの流れにおける、PC側の取り込み口にあたります。

```powershell
venv\Scripts\python.exe manager\watch_inbox.py
```

| オプション | 意味 | デフォルト値 |
|---|---|---|
| `--watch-dir` | 監視対象フォルダ | リポジトリ直下の `incoming/` |
| `--db` | 取り込み結果を保存するSQLite DBのパス | リポジトリ直下の `manager.db` |
| `--images-dir` | 原画像の恒久保存先 | リポジトリ直下の `images/` |
| `--use-vlm` | VLM（Ollama）を使う場合に指定（デフォルトは無効） | 無効 |
| `--no-save` | DBへ保存せず表示のみ行う（従来の動作） | — |

- 監視フォルダに画像（`.jpg`/`.jpeg`/`.png`）を置くと自動検出され、パイプラインで読み取りが
  実行されてDBへ保存されます。VLMも使う場合は起動時に`--use-vlm`を付けてください。
- 画像と**同じ名前のサイドカーJSON**（`example.jpg` なら `example.json`）を一緒に置くと、
  `local_id`/`captured_at`/`device_name`/`operator_value`/`operator_note`/`scale_min`/`scale_max`
  の各フィールドがメタデータとして保存されます。どの項目も省略可能で、サイドカーJSONが無くても
  画像だけで取り込めます（その場合の機器名は`unknown`になります）。
- サイドカーJSONが画像より**後に**届いても（または書き終わりが遅れても）、取り込み済みの記録へ
  機器名（`unknown`のものだけ）と現場真値を反映します。読み取り値・判定は変えず、記録も増やしません。
- `operator_value`/`scale_min`/`scale_max`のいずれかを入れると、その画像の**現場真値**として
  `image_truths`テーブルにも保存されます（同じ画像を再取り込みすると、JSONに書いた項目だけ上書き）。これは
  「自動読み取りがどれだけ合っていたか」を後から検証するためのデータで、`meter_readings`
  （自動読み取り結果）とは別のテーブルです。
- 中間検出結果（目盛り・針・中心点等）を描き込んだオーバーレイ画像も`overlays/`フォルダに
  自動保存され、`app.py`の記録一覧で行を選ぶと表示されます（`--overlays-dir`で保存先変更可）。
- 保存された原画像は `images/` フォルダに**SHA-256内容ハッシュ名**（`<内容ハッシュ>.jpg`等）で
  恒久保存されます。**同一内容（同一ハッシュ）の画像は重複排除され、2回目以降は取り込まれません**
  （コンソールに「重複画像のためスキップしました」と表示されます）。この判定には `app.py` の
  手動読み取りの記録も含まれ、Webで先に読んだ画像を受信箱へ送っても新しい記録は作られず、
  サイドカーの真値だけがその記録へ反映されます（Webで付けた機器名は変わりません）。
- 受信箱の画像は、同名サイドカーJSONの反映が終わるまで削除・移動しないでください。
  後着JSONの反映時に受信箱の画像からハッシュを計算し直すため、画像が無いと反映されません。
- 起動時に監視フォルダ内に既にある画像も、まとめて取り込みます。
- 取り込んだ結果は `app.py`（Web UI）の「記録」タブから一覧を確認できます
  （両方ともデフォルトで同じ `manager.db` を読みます）。
- 停止は `Ctrl+C` です。

### 保存済み画像を別のパイプライン版で再処理する

`manager/reprocess.py` は、`images/` に保存済みの原画像を指定したパイプライン版で一括再処理し、
結果を新しいレコードとして追加するコマンドです。パイプラインを改良した前後で結果を比較したい
ときに使います。

```powershell
# リポジトリ直下で実行。--pipeline-version は必須
venv\Scripts\python.exe manager\reprocess.py --pipeline-version v1
```

| オプション | 意味 | デフォルト値 |
|---|---|---|
| `--images-dir` | 再処理する原画像フォルダ | リポジトリ直下の `images` |
| `--db` | 保存先SQLite DBのパス | リポジトリ直下の `manager.db` |
| `--pipeline-version` | 保存するパイプライン版（**必須**） | なし（指定必須） |
| `--use-vlm` | VLM（Ollama）を使用する（デフォルトは無効） | 無効 |

- `--images-dir` 内の `.jpg`/`.jpeg`/`.png` を1枚ずつ再処理します。
- **既存レコードは上書きしません。** 再処理の結果は新しいレコードとして追記され、
  `pipeline_version` 列に指定した版が記録されます。同じ画像に対する複数版の結果が
  履歴として並ぶことになります。
- 終了時に成功した件数と、再処理に失敗した画像のパスが表示されます。

### 現場真値をgroundtruth.jsonへ書き出す / 精度を評価する

`manager/groundtruth.py`は、取り込み時に保存された現場真値（`image_truths`テーブル）を
まとめてJSONへ書き出すコマンドです。

```powershell
venv\Scripts\python.exe manager\groundtruth.py --output groundtruth.json
```

`manager/groundtruth_eval.py`は、その現場真値と自動読み取り結果（`meter_readings`）を
画像ハッシュで突き合わせ、`evaluate.py`と同じ指標（引用誤差[%FS]・許容誤差内件数など）で
精度を集計するコマンドです。開発時用の`evaluate.py`が手作りのgroundtruth.jsonを使うのに対し、
こちらは**実際の運用で取り込まれたデータ**をそのまま評価できます。

```powershell
venv\Scripts\python.exe manager\groundtruth_eval.py
```

| オプション | 意味 | デフォルト値 |
|---|---|---|
| `--db` | 読み込むSQLite DBのパス | リポジトリ直下の `manager.db` |
| `--tolerance` | 許容する引用誤差（%FS） | `2.5`（JIS 2.5級相当） |
| `-o` / `--output` | 評価結果JSONの出力先 | 省略時は標準出力の集計のみ |

- 現場真値（`operator_value`/`scale_min`/`scale_max`）がすべて揃っている画像だけが評価対象になります。
- 評価対象が0件の場合はエラーにせず「評価対象のImageTruthがありません」と表示します。

---

> 旧スクリプト（`ocr_meter.py`, `paddletest.py`）専用の依存関係（`pytesseract`等）は
> 現行パイプラインでは使わないため`requirements.txt`から外してあります。これらの
> スクリプトを使う予定がなければ気にしなくて大丈夫です。

---

## 3. Ollamaのインストール

VLM（Qwen3-VL）を動かすためのランタイムです。

1. https://ollama.com/download からWindows版をダウンロードしてインストール
2. インストール後、タスクトレイに常駐し、バックグラウンドでOllamaサーバーが自動起動します
3. インストール確認：

```powershell
ollama --version
```

**バージョン0.12.7以上が必要です**（Qwen3-VLの動作要件）。古い場合はOllamaを再インストールするか、公式サイトから最新版を入れ直してください。

---

## 4. Qwen3-VLモデルの取得

```powershell
ollama pull qwen3-vl:4b-instruct
```

- ダウンロードサイズ：約3.3GB
- 4Bモデルで、通常のノートPC（GPU無しでも動作、GPUがあれば高速化）を想定したサイズです
- `-instruct`は思考プロセスを持たない版です。通常版（`qwen3-vl:8b`等）は回答前に内部推論トークンを消費するため応答が数倍遅くなります
- 取得できたか確認：

```powershell
ollama list
```

`qwen3-vl:4b-instruct`が表示されていればOKです。

### 動作確認（任意）

```powershell
ollama run qwen3-vl:4b-instruct "こんにちは"
```

何かしら応答が返ってくればセットアップ完了です（`Ctrl+D`または`/bye`で終了）。

---

## 5. アプリの実行

VSCodeのターミナル（venvが有効化されている状態）で：

```powershell
python main_sotuken.py
```

GUIウィンドウが開けば起動成功です。「画像を開く」から解析したいメーター画像を選択してください。

---

## トラブルシューティング

### 「Ollamaをインストールしたのに、VSCodeのターミナルで`ollama`コマンドが見つからない」

Windowsでは、インストーラーがPATH環境変数を更新しても、**既に開いているターミナルやアプリはその変更を認識しません**（新しく起動したプロセスにしか反映されない）。インストール後にVSCodeを開きっぱなしにしていた場合によく起こります。上から順に試してください。

1. **VSCode内のターミナルタブを閉じて、新しく開き直す**
   ターミナルパネルのゴミ箱アイコンで閉じて、「+」で新規ターミナルを開く。これで直ることが多いです。

2. **それでも直らなければ、VSCodeを完全に終了して開き直す**
   「ウィンドウの再読み込み」ではなく、VSCodeアプリ自体を終了（×で閉じる、またはタスクバーから終了）してから再起動してください。VSCode自体もPATHを起動時にしか読み込みません。

3. **それでも直らなければ、PATHに本当に登録されているか確認する**
   PowerShellターミナルで実行：
   ```powershell
   [Environment]::GetEnvironmentVariable("Path", "User") -split ";" | Select-String -Pattern "Ollama"
   ```
   何も表示されない場合、PATHに登録されていません。以下の手順で手動追加してください：
   - Windowsキー→「環境変数を編集」と検索して開く
   - 「ユーザー環境変数」の`Path`を選択→「編集」→「新規」
   - `%LOCALAPPDATA%\Programs\Ollama`（通常は`C:\Users\<ユーザー名>\AppData\Local\Programs\Ollama`）を追加してOK
   - PC（またはWindowsへのログイン）を再起動して反映させる

4. **最終手段：Windowsを再起動する**
   まれにログインセッション全体の環境変数キャッシュが原因のことがあります。

### 「`ollama run`で"CUDA error: device kernel image is invalid"というエラーが出る」

```
Error: 500 Internal Server Error: llama-server process has terminated: exit status 0xc0000409...: CUDA error
CUDA error: device kernel image is invalid
```

このエラーはPythonコード側の問題ではなく、**GPUの世代とOllamaに同梱されているCUDAカーネルの互換性問題**です。GPUドライバが古い、またはGPUのアーキテクチャがOllamaの対応範囲外の場合に発生します。

1. **まずNVIDIAドライバを最新版に更新する**（最も多い原因）
   [NVIDIA公式サイト](https://www.nvidia.com/Download/index.aspx)から最新ドライバを入れてPCを再起動し、再度試す

2. **それでも直らない場合は、CPUのみで動かす（回避策）**
   処理は遅くなりますが動作はします。PowerShellで環境変数を設定：
   ```powershell
   [Environment]::SetEnvironmentVariable("OLLAMA_LLM_LIBRARY", "cpu", "User")
   ```
   設定後、タスクトレイのOllamaを完全に終了してから再起動（またはPC再起動）し、再度試してください。

3. GPUの世代が古すぎる/新しすぎる等で根本的に非対応の場合、2のCPUモードが唯一の回避策になります

### その他

- **VLM関連の処理がエラーになる/固まる**：タスクトレイでOllamaが起動しているか確認してください。`ollama list`がエラーなく実行できればサーバーは動いています
- **`pip install`でエラーが出る**：venvが有効化されているか（プロンプトの先頭に`(venv)`と出るか）を確認してください。有効化されていない場合、正しいPythonにインストールされず`main_sotuken.py`実行時に`ModuleNotFoundError`になります
- **RapidOCRの初回実行が遅い**：初回のみ内部でモデルファイルをダウンロード/検証するため時間がかかります。2回目以降は速くなります


---

## USB自動吸い出しの実行（オフライン撮影画像の取り込み）

スマホ（Android）が工場内などのWi-Fi圏外で撮影した場合、画像は端末内の送信箱（`outbox`）に保存されます。PCとUSB接続した際に自動でPCへ吸い出すには、`manager/usb_pull.py` を実行します。

### 前提条件
- スマホ側で **「USBデバッグ」** が有効になっていること（Androidの「設定」→「開発者向けオプション」→「USBデバッグ」をオンにし、PC接続時にデバッグ接続を許可してください）。
- PCで `adb` コマンドが利用可能であること（環境変数 `ADB`、`PATH`、または `%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe` に配置）。

### 各プロセスの並行起動
`app.py`、`watch_inbox.py`、`usb_pull.py` をそれぞれ別のターミナルで起動して運用します。

1. **Web UI（兼 スマホWi-Fi受信口）の起動**:
   ```powershell
   .\venv\Scripts\python.exe run_pc.py
   ```
   ※従来どおり `.\venv\Scripts\python.exe -m streamlit run app.py` でも起動できますが、`run_pc.py` を使うとブラウザを開く前から受信口が確実に立ち上がります。
2. **フォルダ監視・自動解析パイプラインの起動**:
   ```powershell
   .\venv\Scripts\python.exe -m manager.watch_inbox
   ```
3. **USB自動吸い出しの起動**:
   ```powershell
   .\venv\Scripts\python.exe -m manager.usb_pull
   ```

スマホをPCにUSB接続すると、端末内の送信箱から撮影画像とサイドカーJSONが自動的に `incoming/` フォルダへ吸い出され、`watch_inbox.py` によって即座に解析・DB登録されます。

---

## 肥大化した記録DBの切り詰め（DBメンテナンス）

過去の不具合により `processed_img` が記録DB（`manager.db`）に保存されてファイルサイズが巨大化（1GB超）している場合、以下のツールで不要データを安全に除去してDBサイズを縮小できます。

```powershell
# 削減見込みの確認（書き換えない）
.\venv\Scripts\python.exe tools/slim_db.py manager.db --dry-run

# 実行（同じフォルダに manager.db.bak_YYYYMMDD_HHMMSS バックアップを作成して更新・VACUUM）
.\venv\Scripts\python.exe tools/slim_db.py manager.db

# バックアップ作成をスキップしたい場合
.\venv\Scripts\python.exe tools/slim_db.py manager.db --no-backup
```
※ `watch_inbox.py` や `app.py` などのDBを使用するプロセスを停止してから実行してください。


---

## QR機器ラベルの作成（現場メーター貼り付け用）

機器一覧のCSVファイル（1列目=機器ID、2列目=機器名）から、A4（10面/ページ）のQRラベルPDFを生成します。

```powershell
# CSVから作成（同じフォルダに 機器ラベル.pdf を出力）
.\venv\Scripts\python.exe tools/make_qr_labels.py 機器一覧.csv

# 出力先を指定する場合
.\venv\Scripts\python.exe tools/make_qr_labels.py 機器一覧.csv -o 出力ラベル.pdf
```

### 入力CSVの形式（UTF-8 または UTF-8 BOM）
ヘッダー行 `機器ID,機器名` がある場合は自動でスキップされます。
```csv
機器ID,機器名
A-101,ボイラー圧力計
P-01,受水槽圧力計
```
- 機器ID: `[A-Za-z0-9._-]` の1〜32文字（空・空白・日本語不可、重複はエラーで中止）。
- 機器名: 1〜64文字（前後の空白は自動除去）。

---

## ファイアウォール設定（PC-スマホ通信 / ポート8765）

スマホ（Android）からPC側の画像受信口（ポート **8765**）へ接続する際、Windowsファイアウォールやセキュリティソフト（ESETなど）にブロックされると通信できません。

### 1. ESET の設定（許可ルール追加 / All Networks）
- ESET の設定画面から **ネットワーク保護 / ファイアウォール > ルール** を開きます。
- プロトコル **TCP**、ローカルポート **8765**（受信/着信）を許可するルールを追加します。
- 対象ネットワーク（プロファイル/ゾーン）は **All Networks**（すべてのネットワーク）を指定します（テザリングや検証用ネットワーク切替時もブロックされないようにするため）。

### 2. Windows ファイアウォールの確認
- 必要に応じて「Windows Defender ファイアウォール」でも受信の規則（TCP ポート 8765）が有効になっているか確認してください。
- 受信側（un_pc.py など）を起動した状態で、同一ネットワーク上のスマホまたは別端末からポート 8765 へ到達できるか確認します。

---

## ファイアウォール設定（PC-スマホ通信 / ポート8765）

スマホ（Android）からPC側の画像受信口（ポート **8765**）へ接続する際、Windowsファイアウォールやセキュリティソフト（ESETなど）にブロックされると通信できません。

### 1. ESET の設定（許可ルール追加 / All Networks）
- ESET の設定画面から **ネットワーク保護 / ファイアウォール > ルール** を開きます。
- プロトコル **TCP**、ローカルポート **8765**（受信/着信）を許可するルールを追加します。
- 対象ネットワーク（プロファイル/ゾーン）は **All Networks**（すべてのネットワーク）を指定します。

### 2. Windows ファイアウォールの確認
- 「Windows Defender ファイアウォール」でも受信の規則（TCP ポート 8765）が有効になっているか確認してください。
- PC側（un_pc.py など）を起動した状態で、スマホからポート 8765 へ接続できるか確認します。
