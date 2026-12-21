# Evv の導入手順

**Evv の本体は Go で作った実行ファイル 1 個です。** Windows では `%LOCALAPPDATA%\Programs\Evv\evv.exe` をユーザーの PATH から呼び出します。Linux・WSL・macOS の配置先は `~/.local/bin/evv` です。実行ファイルがあれば、管理者権限、Python、Go、仮想環境の準備は不要です。

## 現在の構成

| 構成要素 | 役割 |
| --- | --- |
| [Evv CLI](../cmd/evv/main.go) | 人と AI が端末で使う共通コマンドです。起動時に Plugin や作業用リポジトリを探しません。 |
| [Plugin](../plugin.json) と [evv-setup](../skills/evv-setup/SKILL.md) | AI に導入を依頼するときに使います。手動導入と同じスクリプトを実行します。 |
| [Product](product-example.md) | アプリ、ボード、配線、製品固有の処理やツールを定義します。SDK やシミュレーターは製品ごとに必要な段階で準備します。 |

**現在の単体版はプレビューです。** ヘルプ、バージョン表示、`evv sim list` が動きます。製品の検証、ビルド、実機操作、シミュレーター起動などは `TODO` を表示し、終了コード 2 を返します。これらを実行する場合は[従来版の手順](python-cli.md)を使ってください。

## 導入する

実行する PC の OS と CPU に合うバイナリを用意します。たとえば Snapdragon 搭載の Windows PC では、開発対象が ESP32 でも Windows ARM64 版を使います。GitHub Releases からの自動取得は未実装です。手元にバイナリがない場合は[開発用ビルド](#開発用ビルド)で作成できます。

### AI に依頼する場合

手元の [evv-setup スキル](../skills/evv-setup/SKILL.md) と実行ファイルの場所を AI に伝えます。Plugin 経由での導入は `/evv-setup` を想定しています。公開版の Plugin からの導入は未検証です。

### 手動で導入する場合

EmbeddedWorkbench のルートで実行します。バイナリのパスは手元の配置に合わせてください。

**Windows（PowerShell）**

```powershell
.\skills\evv-setup\scripts\install.ps1 -BinaryPath .\dist\evv.exe
Get-Command evv
evv --version
evv --help
```

インストーラーはユーザーの PATH に Evv のディレクトリを一度だけ追加します。ほかの端末では開き直しが必要な場合があります。更新時は新しいバイナリを指定して同じ手順を繰り返します。

**Linux・WSL・macOS**

```sh
sh skills/evv-setup/scripts/install.sh ./dist/evv
export PATH="$HOME/.local/bin:$PATH"
evv --version
evv --help
```

必要なら `export` の行をシェルの設定ファイルに追加します。WSL 内で使うときは Linux 版を用意します。

### 開発用ビルド

ソースから作るときだけ Go 1.22 以降を使います。EmbeddedWorkbench のルートで次を実行します。Linux・WSL・macOS では出力名を `dist/evv` に変更します。

```sh
go test ./...
go build -trimpath -o dist/evv.exe ./cmd/evv
```

## Product で使う

```sh
cd ../EvvBlink-RPI5
evv sim list
```

`product.json` に宣言されたシミュレーターを表示します。製品スクリプトの実行、SDK の検査、VM の起動は行いません。

## 決まっていること

**製品の作り方は Product が定義し、Evv CLI はその手順を呼び出します。** 人も AI も同じコマンドを使います。製品固有のビルドや試験の手順は、配線と一緒に Product リポジトリで版管理します。

### 配線からアプリの設定を作るまで

| 担当 | 決めること |
| --- | --- |
| Evv | 配線を記述する共通の形式と、ビルドや試験を呼び出すコマンド |
| Board | 物理ピンと GPIO 番号の対応など、ボード固有の情報 |
| App | アプリの動作と、動作に必要な入力や設定の受け取り方 |
| Product | 実際の配線と、配線情報を App や起動処理が使える形に変換する方法 |

たとえば Pi 5 版 Blink では、Product の `hardware/connections.csv` にボタンの接続先を物理ピン 11 と記録します。Board の定義では、この端子は GPIO 17 です。Product の `build.py` が両者を照合し、実機用の `pins.h` と仮想環境用の `gpio.csv` を生成します。

実行時は Product の `src/main.cpp` が GPIO 17 を読み、押されたかどうかを App に渡します。App はピン番号を知る必要がありません。別の製品で設定を JSON や起動引数で渡す場合も、その変換は Product が担います。

## 未決定のこと

- [配線の読み込みと検査](../embedded_workbench/wiring.py)と [Linux の疑似デバイス管理](../embedded_workbench/linux_sim.py)を、Go 版、共有ツール、シミュレーターのどこで提供するか。
- 既存 Product が読み込む共通モジュールの配布方法と、製品ごとの互換性の維持方法。

[共通コマンドと配布構想](cli-and-setup.md#将来の-todo)に移行中の項目をまとめています。

[前に戻る ― Evv Product の実装例](product-example.md) · [目次に戻る](../README.md#ドキュメントを読む順番) · [次へ進む ― 設計思想](concept.md)
