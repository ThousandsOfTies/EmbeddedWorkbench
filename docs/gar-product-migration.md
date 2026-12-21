# GAR から Evv Product への移行

## EvvBlink を基準にした製品の構成

EvvBlink の ESP32 DevKit・RP2350-PLUS・Lyra Plus 版は、同じコミットの `evv-app-blink` を選び、製品ごとにボードと配線を変えています。ボタンの押下判定と点滅の状態は App が持ち、各製品のエントリーポイントがボードの I/O に接続します。この構成で Raspberry Pi 5 版を追加し、GAR の既存製品9件にも同じ責務の分け方を適用しました。 [EvvBlink-LyraPlus の構成例](https://github.com/ThousandsOfTies/EvvBlink-LyraPlus)

| 層 | 持つ情報と処理 |
| --- | --- |
| App | 製品動作、状態、制御、テレメトリー。複数の Product がコミットを固定して参照する。 |
| Board | CPU・ABI・OS・SDK、端子と Linux デバイスの対応、起動要件。Product は `product.json` でプロファイルを選ぶ。 |
| Product | App と Board の組み合わせ、部品と配線、ビルド・起動フック、WebPanel と仮想 I/O の接続、製品固有の確認手順。 |
| 共有ツール | `evv` のコマンドとローカル起動・停止、`gpio-sim` の準備、既存の Web Bridge、CUSE デバイスモデル、WebPanel 部品。Bridge とデバイスモデルは Product が固定した `evv-tools` から使う。 |

製品の配線は `hardware/` に集約します。仮想環境でデバイス番号が変わる製品は、物理配線と差分 CSV からシミュレーション用の設定を生成します。WebPanel は部品の操作を仮想デバイスへ渡し、アプリがデバイスに書き込んだ結果を表示します。配布先、デバイス識別子、通信プロトコルとの互換性が必要な箇所では、内部の `gar-*` 識別子を維持します。

### Product のディレクトリと更新手順

`repos/` には別の Git リポジトリをサブモジュールとして配置します。Product 固有のソースは従来の `src/`、`firmware/`、`scripts/` などに置きます。リポジトリ名が変わっても、製品から参照するパスは役割ごとに共通です。

| Product 内の場所 | リポジトリ | `product.json` の項目 |
| --- | --- | --- |
| `repos/app/` | `evv-app-*` | `components.application` |
| `repos/board/` | `evv-board-*` | `components.board` |
| `repos/tools/` | `evv-tools` | `components.tools` |

共有部品の変更は先に各リポジトリの `main` に統合します。そのコミットで利用製品を検証し、Product の `main` に固定します。通常のビルドでは固定した版を使い、最新のブランチを自動取得しません。

新規取得には `git clone --recurse-submodules` を使います。旧配置から更新する際は、各サブモジュールに手元だけの変更がないことを確認し、別のディレクトリへの新規取得で比較できます。更新済みの作業ツリーでは `git submodule sync --recursive`、`git submodule update --init --recursive`、`evv product validate` の順に確認します。

新規 Product は `product.json` の `components` と `board_profile` を先に決めます。`evv.target_build` と `evv.simulation_build` は、それぞれのビルドを Product 内のスクリプトに接続します。`evv.simulator` には前面起動用の `run`、ループバックの `health_url`、実際の入出力を確かめる `test` を指定します。ビルド・試験フックにはスクリプトの相対パスか、先頭をスクリプトとして引数を並べた配列を指定できます。

## この PC での試験結果

Snapdragon の Windows ARM64 上で Debian 13 の WSL 2 を使用し、`6.18.58.1-microsoft-standard-WSL2-evv+` の `gpio-sim` と CUSE に仮想周辺機器を接続しました。10件で `evv product validate`、シミュレーションのビルド、起動、応答確認、試験、停止を実行しました。

| Evv Product | WSL 2 で確認した経路 | 実機向け成果物・残作業 |
| --- | --- | --- |
| Blink-RPI5 | 配布用の静的リンク ARM64 ELF で、仮想ボタンが LED の反転間隔を 500 → 125 → 500 ms に変更。長押しは一回。 | ELF 作成済み。Pi 5 上での SHA-256 と実配線の照合が残る。 |
| AdhocApp-RPI5 | ボタンから状態 LED、仮想 RFID から活動 LED と SSD1306 の画素まで確認。 | Pi 5 の物理ポートは `planned`。共有 VL53L0X は 300 mm 固定で、WebPanel の距離変更を反映する処理が必要。 |
| MyFriend-OrangePiZero2W | ARM64 配布パッケージの ELF を SHA-256 照合して起動し、GC9A01 の実描画と PCA9685 の PWM・停止を確認。 | パッケージ作成済み。実機照合、物理オーディオ、Gemini Live は別途評価。 |
| MyFriend-LyraZeroW | WSL 用のネイティブビルドで、仮想ノブと GC9A01 の実描画を確認。 | 実機用 ARMv7 パッケージには Lyra Zero W の SDK が必要。 |
| ServoPet-Lyra | WSL 用のネイティブビルドで、仮想 PCA9685 の中立、歩行開始、全出力停止を確認。 | 実機用 ARMv7 パッケージには公式 RK3506 ツールチェーンと sysroot が必要。 |
| ServoPet-IMX91S | 実機パッケージ用の静的リンク ARM64 ELF をコピーして SHA-256 を照合し、仮想 PCA9685 の中立、歩行開始、全出力停止を確認。 | App の ELF 作成済み。書き込み用パッケージには FRDM-IMX91S の BSP 一式が必要。 |
| StreamTx-RPI5 | 配布版と同じ Python App で、GStreamer のテストパターン、ILI9341 の実描画、App が受けたノブ入力を確認。 | ターゲットパッケージ作成済み。実カメラと受信機との組み合わせ試験が残る。 |
| StreamRx-Lyra | WSL 用のネイティブビルドで、ILI9341 の実描画と App が受けたノブ入力を確認。 | 実機用 ARMv7 パッケージには RK3506 Buildroot SDK と GStreamer sysroot が必要。送受信の組み合わせ試験が残る。 |
| VibeRemote-M5StickC | 同じ DeviceApplication の Node.js + WASM 版で、ボタン A と 135×240 の LCD を確認。応答はテストデータ。 | ESP32 用ファームウェア作成済み。実機の通信と音声は別途評価。 |
| VibeRemote-M5StickS3 | 移行時は Node.js + WASM で共通 App を確認。その後、[パッチ適用版 Renode と StickS3 モデル](renode-sticks3.md)で配布用 BIN を起動し、WebPanel で A・B 入力と 135×240 の液晶表示を確認。 | 配布用 BIN の SHA-256 を照合済み。実機の通信と音声は別途評価。 |

バイナリの一致を確認した範囲は、Blink と Orange Pi の配布成果物、FRDM-IMX91S の BSP パッケージ用 App ELF、VibeRemote-M5StickS3 の配布用 BIN です。Linux で同じ ELF を使うには CPU 命令、ABI、ライブラリ、使用するデバイス API の互換性が必要です。実機への展開時は SHA-256 も現地で照合し、信号のタイミング、配線、電気特性、ボード固有のドライバーを確認します。Lyra 系の ARMv7 製品を PC 用にビルドした試験と、ESP32 系製品の WASM 試験では、共通 App が仮想入出力で動くことを確認しています。

## 実行の入口

対象 Product をサブモジュール込みで取得し、同じ Linux 環境に Embedded Workbench をインストールします。Windows の ARM64 機では ARM64 の WSL ディストリビューションを使います。

```sh
git submodule update --init --recursive
evv product validate
evv sim list
```

次に `evv sim build` を実行します。Blink の Pi 5・Orange Pi 版と MyFriend-OrangePiZero2W は、事前に `evv product build` で配布成果物を用意してください。ServoPet-IMX91S の ARM64 試験も実機用 App を再利用します。BSP を用意せず App だけを作る方法は [Product の README](https://github.com/ThousandsOfTies/EvvServoPet-IMX91S) を参照してください。

`gpio-sim` や CUSE を使う Product の起動・確認・停止は、仮想デバイスの操作権限がある専用 Linux ゲストの、同じ root 環境から実行します。Node.js + WASM の Product は一般ユーザーで実行できます。

```sh
evv sim start
evv sim status
evv sim test
evv sim stop
```

前面起動には `evv sim run` を使います。管理モードのログは `evv sim logs` で確認できます。ファイルは `start` が表示する Linux の `/var/tmp/evv-<UID>/` にあります。WebPanel はループバックで公開します。固定の仮想デバイスを使う Linux Product は、同じゲストで一つずつ起動します。

ビルド・実行の共通依存は Python 3.11 以上、C/C++ コンパイラーと Make、OS 側の `gpio-sim`・configfs・CUSE、`libfuse3-dev` と Python の `aiohttp` です。Stream は GStreamer の開発ヘッダーと実行プラグイン、Tx は Python の GStreamer・SPI・GPIO バインディングも使います。Debian では `textoverlay` が `gstreamer1.0-x` に入っています。MyFriend の Orange Pi 版は Node.js 24 系、VibeRemote のシミュレーションビルドは製品指定の Node.js と Emscripten を使います。

## TODO

- [ ] Pi 5 と Orange Pi に検証済みの成果物を配布し、実機の SHA-256 と周辺機器の動作を照合する。FRDM-IMX91S は BSP を用意してパッケージ化してから同様に確認する。
- [ ] Lyra 系の各 SDK で ARMv7 の成果物を作り、実機の起動と I/O を検証する。AdhocApp の Pi 5 向け物理ポートは、RP1 の GPIO・I²C・SPI を実機で確認してから `planned` を更新する。
- [ ] Streams の隔離ゲストを組み合わせて、送信・発見・受信・再接続を既存のシナリオで再検証する。ブラウザーのカメラ入力は `v4l2loopback` が動く Linux で別に確認する。
- [ ] AdhocApp の WebPanel で変更した距離を共有 VL53L0X モデルに反映する。
- [ ] M5Stick のファームウェアを対象機種で確認し、物理通信と音声を検証する。MyFriend のヘッドレス音声も別に確認する。

[前に戻る ― 開発環境の再開手順](README.md) · [目次に戻る](../README.md#ドキュメントを読む順番) · [次へ進む ― Linux SBC と MCU の仮想デバイス接続](virtual-board-adapters.md)
