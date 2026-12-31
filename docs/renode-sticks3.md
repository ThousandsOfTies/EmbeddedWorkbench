# StickS3 のバイナリ透過シミュレーション

2026-12-20 に Windows ARM64 と WSL 2 の Debian ARM64 で Renode 1.17.1 を使用した。対象は M5Stack StickS3（K150）と EvvVibeRemote-M5StickS3。

## 実機用 BIN と WebPanel で確認した範囲

**StickS3 では、パッチ適用版 Renode と Evv のボードモデルを組み合わせ、VibeRemote の実機用 BIN を無変更で起動できた。** WSL 2 の Debian ARM64 上で Renode が ESP32-S3 の Xtensa 命令をエミュレートする。WebPanel で確認したのは、ボタンを押してから実機用アプリが液晶を描き直すまでの動作である。

| 項目 | 観測した結果 |
| --- | --- |
| PSRAM | Octal PSRAM の識別、モードレジスタ、調整用転送をモデル化。ESP-IDF が 8 MiB を初期化し、64 KiB ページを割り当てた。 |
| デュアルコア | CPU0 のクロック・リセット制御と起動アドレス書き込みを受けて CPU1 が ROM から起動。`call_start_cpu1` に到達した。 |
| ESP-IDF / FreeRTOS | 割り込み行列、コア間割り込み、SYSTIMER を追加。`vTaskStartScheduler`、`xPortStartScheduler`、`app_main` を観測した。 |
| VibeRemote | M5GFX が GPIO 47・48 から M5PM1 を検出。LVGL 初期化後、Arduino の `setup()` が終了し、`loop()` が繰り返し実行された。 |
| WebPanel | ブラウザーで「PC接続待ち」→ B 長押し →「セッション」→ A →「PC接続待ち」を確認。復帰前後の画素は一致した。 |

### 試験の経路

```text
ブラウザーの StickS3 A/B → ローカル HTTP → GPIO11/12（負論理）
                                         ↓
ROM → bootloader.bin → firmware.bin → VibeRemote / LVGL
                                         ↓
ブラウザーの canvas ← RGB565 ← 仮想 ST7789P3 ← SPI3 / D/C / CS
```

配布物の 4 ファイルを読み、SHA256SUMS と照合した。ELF は BIN 内のダイジェストとの一致を確認して計測用のシンボルだけに使った。実行中の PC の変更、関数のスキップ、WASM への切替は行っていない。

ブラウザーの共有部品は evv-tools の `m5sticks3.mjs` と `framebuffer.mjs`。ボード側が FIFO と GDMA の送信データから縦 135 × 240 のウィンドウを復元し、Product が表示・操作とローカル HTTP を担当する。初期検証（2026-12-20）は Renode の標準出力と一時ファイルを利用していたが、2026-12-31 に `S3.cs` / `gpio.py` / `i2c.py` / `evv_bridge.py` / `session.py` を [通信仕様 v1](virtual-device-protocol.md)（バス別 TCP JSON Lines + `services.json`）へ移行し、WSL 2 ARM64 Renode 1.17.1 上で `EvvKoyori-M5StickS3` の無変更 `firmware.bin` によるライブ E2E 試験（5 サービス接続・LCD 64,800 B 描画・ボタン A 押下・音声合成 `lag-1=0.9717`）に合格した。

### 再現手順

1. EvvVibeRemote-M5StickS3 の `repos/board/simulation/renode/README.md` に従い、下記パッチを適用した Renode、ESP32-S3 の ROM、配布用 BIN 一式と対応する ELF を用意する。`xtensa-esp32s3-elf-nm` を PATH に置く。
2. Product 直下で次のコマンドを実行する。各変数は用意したファイルのパスを指す。

   ```sh
   python3 -B simulation/renode.py --renode "$RENODE" --rom "$ESP32S3_ROM" --elf "$FIRMWARE_ELF"
   ```

3. 表示された URL を開く。「動作中」になったら B を長押しして一覧を開き、A で戻る。減光中の最初の操作では明るさだけが戻る。試験時はセッションが 1 件のため、B 短押しでも選択先は同じだった。終了は Ctrl+C。

`evv sim start` が現在起動するのは Node.js + WASM による App の補助試験である。上記の Renode 経路は独立して起動する。

### 実機で確認する範囲

本番の PC 中継、BLE 無線、USB 通信、音声、実機とのタイミングや消費電力の一致はこの試験の対象外。電池残量・充電状態は簡易モデルの値である。

### 公式版との差分

検証には Renode 1.17.1 が参照する tlib `c04522a` に、ボード同梱の `simulation/renode/tlib-esp32s3.patch` を適用した。パッチは次の 3 件の修正をまとめている。上流には個別の PR として提出した。

| 上流 PR | CPU 実装の変更 | VibeRemote で必要だった箇所 |
| --- | --- | --- |
| [#79](https://github.com/antmicro/tlib/pull/79) | RER / WER でデバッグ制御レジスタの EnableOCD を読み書きする | ブートローダーによるデバッガ接続状態の確認 |
| [#80](https://github.com/antmicro/tlib/pull/80) | ESP32-S3 で既存の浮動小数点命令の実装を有効にする | 液晶初期化時の `float.s` |
| [#81](https://github.com/antmicro/tlib/pull/81) | 非整列アクセスに対応する命令で指定したバイトアドレスを保つ | NimBLE 初期化時の HCI コマンド番号の読み取り |

CPU の修正とは別に、Evv のボードリポジトリが PSRAM、第 2 コアの起動制御、割り込み、タイマー、GPIO、I²C、SPI3 と液晶などをモデル化する。以下は原因を切り分けたときの比較記録である。

## 以前の試験 · ERI のみを修正した場合

Renode の CPU 実装に [antmicro/tlib PR #79](https://github.com/antmicro/tlib/pull/79) を提出した。デバッグ用 ERI を持つ CPU で、DCRSET と DCRCLR から同じ EnableOCD ビットを読み書きできるようにした。未対応の外部レジスタや制御ビットは引き続きエラーにする。製品の命令や PC を書き換える処理は加えていない。

| Windows 版 Renode で使った Xtensa ライブラリ | 同じ配布用 BIN を ROM から起動した結果 |
| --- | --- |
| 1.17.1 公式配布版と、同版の tlib `c04522a` を自前ビルドした未修正版 | ブートローダーの `0x403ccf8e` で停止 |
| `c04522a` に同じ差分を適用した版と、上流 master を基にした [修正版 `fd932b6`](https://github.com/antmicro/tlib/commit/fd932b6ada8257abe0af6378df827ddeb8ff22e3) | ブートローダーがアプリの `call_start_cpu0`（`0x403779e0`）を呼んだ。ESP-IDF の初期化は未完了 |

この時点の修正版の UART には `PSRAM ID read error: 0x00000000` が出た。続いて第 2 コア起動用のレジスタ（0x600c0000、0x600c0004）へのアクセスに対応するモデルがなく、試験終了時の PC は `0x40041a7f` だった。この段階では `app_main` に到達しなかった。その後、冒頭の試験で両コアの起動と `setup`・`loop` の実行を確認した。

PR 本文には製品のイメージを必要としないテストがある。ESP32、ESP32-S2、ESP32-S3 で読み出しが `0 → 1 → 1 → 0`、再セット後の CPU リセットで `0` に戻ることを確認した。修正版でも UART、GPIO、SPI2 と ST7789 の単体試験は通過した。

## 公式配布版での 6 項目の結果

| 項目 | 判定 | 観測したこと |
| --- | --- | --- |
| 1. ESP32-S3 の ELF | 通過 | Xtensa LX7 用にビルドした最小 ELF を読み込み、コードを実行した。 |
| 2. UART | 通過 | 最小 ELF から UART0 に `S3` と改行が届いた。別の試験で Espressif ROM の起動メッセージも確認した。USB CDC は未確認。 |
| 3. ESP-IDF の初期化 | 途中 | 診断用に実機用 ELF を直接ロードすると、`call_start_cpu0` からキャッシュ設定、eFuse チェック、`esp_spiram_init` への進入を観測した。初期化の完了、FreeRTOS と `app_main` への到達は確認できなかった。 |
| 4. GPIO 入出力 | 単体で通過 | 専用 ELF が A・B の入力を読み、バックライト出力と LCD の CS・D/C を操作した。入力 5 状態の UART 値は `0 → 1 → 2 → 3 → 0`。 |
| 5. SPI と LCD | 単体で通過 | 専用 ELF の SPI2 送信 34 回を全バイト照合。ST7789 の 2 画素が黒／黒、赤／黒、黒／青、赤／青、黒／黒と変化した。 |
| 6. VibeRemote の配布用 BIN | 未達 | ROM がブートローダーを読み込んで SHA-256 を照合し、その先頭 `0x403c98d0` へ到達。アプリ領域のマッピング後、ブートローダー内で停止した。アプリの先頭 `0x403779e0` には到達していない。 |

## 公式配布版の起動試験と切り分け

### 配布物をフラッシュに置いてリセットから起動

`bootloader.bin`、`partitions.bin`、`boot_app0.bin`、`firmware.bin` をそのまま 8 MiB の仮想フラッシュに配置した。シミュレータ上の ROM リセットベクタから起動し、UART の `SPI_FAST_FLASH_BOOT` とブートローダー先頭の通過を確認した。Windows 版で繰り返し同じ位置に停止した。

```text
bootloader.bin  PC=0x403ccf8e  20 62 40  rer a2, a2
CPU abort: reading from external register not yet supported.
```

### 実機用 ELF の入口から初期化を調べる

WSL 上で ROM に初期化を行わせた後、実機用 ELF をロードした。別の短い起動コードがスタックと Xtensa のレジスタウィンドウを用意し、ELF のエントリを呼び出した。この試験ではブートローダーがアプリを起動する部分を通らない。上表の 3 と 6 で到達点が異なる理由がここにある。

```text
firmware.elf    PC=0x40378af6  20 62 40  rer a2, a2
esp_cpu_in_ocd_debug_mode → cpu_ll_is_debugger_attached
```

どちらも同じ命令で停止した。[ESP-IDF の CPU HAL](https://github.com/espressif/esp-idf/blob/v4.4.7/components/hal/esp32s3/include/hal/cpu_ll.h#L162-L168) は外部レジスタを読み、デバッガの接続状態を調べる。命令を置き換えたり、戻り値を固定したりしていない。フラッシュの一部コマンドにも未対応のログがある。外部レジスタの読み出しだけで起動問題がすべて解決するとは判断できない。

## 単体試験用 ELF での GPIO・SPI2・LCD の確認

```text
Renode モニターからボタンの入力レベルを設定
    ↓
GPIO 入力 → 単体試験用 ELF → UART0 の出力値
                       ├→ GPIO 出力 → BL、CS、D/C
                       └→ SPI2 FIFO → ST7789 → 2 画素を読み戻す
```

[Renode 1.17.1](https://github.com/renode/renode/releases/tag/v1.17.1) の Xtensa CPU、UART、ST7789 などを使った。[標準の ESP32 SPI モデル](https://github.com/renode/renode-infrastructure/blob/137582ff0564c25f0bf3ea24870018c87a66f88c/src/Emulator/Peripherals/Peripherals/SPI/ESP32_SPIController.cs#L24-L25) はフラッシュ用のため、Board 側で GPIO と汎用 SPI2 の同期送信に必要なレジスタを実装した。試験は ESP-IDF の低レベル関数とレジスタ定義を使用し、ゲストが書いた SPI バイト列を直接コントローラに渡した。

この SPI2 単体試験の LCD は Renode 標準の ST7789 表示バッファを使う。[StickS3 の実パネル](https://docs.m5stack.com/en/core/StickS3) の向きや全画面表示、DMA、割り込み、BLE、USB、電源制御は未確認。今回の単体試験は Renode 内で完結する。[TCP アダプタと WebPanel への接続](virtual-board-adapters.md)は別途検証する。

## 試験用ファイルとハッシュの照合

Product 直下から `repos/board/simulation/renode/README.md` の手順を使う。出力先には毎回、Renode コマンド、UART、実行ログが残る。Windows 版では WSL でビルドした 2 本の試験用 ELF を再利用し、配布用 BIN の起動結果と別に判定した。破損・切り詰めた BIN と、組み合わせの異なる ELF が拒否されることも確認した。

| 検証に使用した成果物 | SHA-256 |
| --- | --- |
| firmware.bin | `32b48b65ccd7a77f6fd5c4204b1db304c467c184ddb542f00ca3416805dab2f2` |
| firmware.elf | `fb635b87c9b3f3cd0e0b54a24ac2ff0258617931b04ac810a35c74769b0eac7b` |

ビルド時の BIN と Product 側の配布用 BIN は一致した。BIN 内に記録された ELF の SHA-256 も照合した。

## 再現性と残件

WSL 上で同梱パッチから tlib を再ビルドし、仮想フラッシュを作り直す起動試験を 10 回行った。全 10 回で両コア、スケジューラ、Arduino の setup と複数回の loop への到達を確認した。WebPanel では通常状態と減光状態からの 2 回のブラウザー試験を行い、一覧表示と復帰を確認した。

開発途中に一度、setup 中に panic_abort を観測した。原因は未特定で、上記 10 回では再現しなかった。起動試験と WebPanel の試験を分けて記録し、失敗時は UART と実行ログを保管する。公式版だけで動くようになるまでは修正版を明示して利用する。既存の WASM 経路も引き続き利用できる。

[前に戻る ― OpenVMM で Linux SBC を動かす](openvmm.md) · [目次に戻る](../README.md#ドキュメントを読む順番) · [次へ進む ― 共通コマンドと配布構想](cli-and-setup.md)
