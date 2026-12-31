# Linux SBC と MCU の仮想デバイス接続

[疑似デバイスと仮想コントローラの通信仕様案 v1](virtual-device-protocol.md) の適用例。**MCU では、開発 PC 上のエミュレータが疑似デバイスの接続点になる。** ファームウェアは通常どおり自分のチップの GPIO、SPI、I²C、UART を操作する。TCP サーバーを開くのはホスト側のアダプタである。

> **正本は [通信仕様 v1](virtual-device-protocol.md)。** `embedded_workbench.vbus`（4 バス D + 共通仮想 IC C + `VBusPanelServer`）、生バス CUSE C アダプター D（`embedded_workbench/vbus/cuse/` の `evv-cuse-i2c` / `evv-cuse-spi`）、`embedded_workbench/linux_sim.py`、OpenVMM 全 4 ファミリー（`blink` / `servopet` / `myfriend` / `stream`、計 10 イメージ再ビルド済み）、Renode ESP32-S3（`S3.cs` / `gpio.py` / `i2c.py` / `evv_bridge.py` / `session.py` — `EvvKoyori-M5StickS3`・`EvvVibeRemote-M5StickS3` 両対応）、および Renode RV32IMC Blink（`EvvBlink-RP2350Plus` `simulation/vbus_renode.py` / `server.py`）は旧 `hardware.sock` / `hw_sim.sock` / IC 内蔵スタブ / `web-bridge` / `aiohttp` / 単一 Bridge `EVV/2` を切り捨て v1 へ完全一本化済み。WSL 2 ARM64・Windows ARM64 上で CUSE ビルド・ライブ E2E 試験（4/4 PASS）、Python 単体試験（`EmbeddedWorkbench` 42/42 OK、StickS3 両リポジトリ 8/8 PASS）、OpenVMM 全ファミリー v1 ライブ試験（`EvvBlink-RPI5` edges `2, 5, 6, 2`、`EvvServoPet-IMX91S` `ch0 off=307` / `air-walk` / `stop`、`EvvMyFriend-OrangePiZero2W` & `LyraZeroW` Display SHA-256 `030737b8…` + PWM/rotary、`EvvStreamTx-RPI5` + `Rx-Lyra` 91 frames / 15.34 fps / lost=0）、`EvvKoyori-M5StickS3` Renode v1 ライブ E2E 試験（LCD 135×240・ボタン A・音声合成 `lag-1=0.9717`）、`EvvBlink-RP2350Plus` Renode v1 ライブ試験（`125 ms 9 edges` / `500 ms 2 edges`）をすべて検証済み。

## どこを共通化するか

以下は目標構成。実線はデータの往復を表す。上段の二つは実行時に選ぶ経路で、同じ接続口に二つのサーバーを立てない。

```mermaid
flowchart TB
  subgraph L["Linux SBC 用の実行環境（WSL 2・Linux VM など）"]
    ELF["Linux アプリ"] <--> DEV["/dev/gpiochipN・i2c-N・spidevB.C"]
    DEV <--> LD["gpio-sim・CUSE と Linux アダプタ"]
  end
  subgraph M["開発 PC 上の MCU エミュレータ"]
    FW["ファームウェア・SDK・RTOS"] <--> SOC["仮想 CPU・メモリ・SoC 内蔵周辺回路"]
    SOC <--> MD["仮想端子やバスに接続する MCU アダプタ"]
  end
  LD <-->|"SBC の場合"| EP["アダプタ D のバス別 TCP サーバー"]
  MD <-->|"MCU の場合"| EP
  EP <-->|"GPIO"| G["GPIO Bridge"]
  EP <-->|"SPI と制御線"| S["仮想 LCD コントローラ"]
  EP <-->|"I²C アドレス別"| I["仮想 PCA9685 等"]
  EP <-->|"UART"| U["仮想シリアル機器"]
  G <-->|"押下・点灯"| P["WebPanel の各部品"]
  S -->|"画素"| P
  I -->|"PWM"| P
  U <-->|"端末表示・入力"| P
```

図の TCP サーバーは接続口の集合であり、中継プロセスは不要。GPIO Bridge と各仮想 IC はそれぞれ D のクライアントになる。例えば PCA9685 が I²C を受けて PWM を出力するまでの経路に GPIO Bridge も WebPanel も入らない。画面を開かずに同じ仮想 IC を自動テストから観測できる。

[共通の名前辞書](service-registry.md) で、各クライアントは D の TCP 接続先を、WebPanel の各部品は GPIO Bridge や仮想 IC の WebSocket 接続先を引く。辞書はデータの中継をしない。パネル全体の HTTP 配信と部品ごとの WebSocket は独立している。

| 境界 | Linux SBC | MCU |
| --- | --- | --- |
| アプリが利用する機能 | Linux のデバイス API | SDK やドライバが使うメモリマップド I/O、割り込み等 |
| D が操作を受け取る位置 | GPIO の外部操作用 sysfs、CUSE の read/write/ioctl 実装 | 仮想 SoC の GPIO 端子、SPI・I²C の接続先、UART の相手 |
| D が読み出しを返す先 | システムコールの呼び出し元 | 仮想 SoC のバス回路。レジスタ、FIFO、割り込みの更新は SoC モデルが担当する |
| 時間の管理 | Linux の単調時計 | エミュレータの仮想時計。IPC の監視にはホストの単調時計を併用 |
| 同じ成果物を使う条件 | 命令セット、ABI、ライブラリ、カーネル API の互換性 | CPU、起動経路、メモリ、利用する周辺回路と割り込みのモデルが必要 |

## MCU の設計例 — M5StickS3

以下は共通の接続設計を示す。[StickS3 の Renode 試験](renode-sticks3.md)では配布 BIN から起動し、GPIO と SPI3 を介した WebPanel 操作を確認した。`S3.cs` / `gpio.py` / `i2c.py` と `evv_bridge.py` は通信仕様 v1（バス別 TCP JSON Lines：`sticks3.gpio` / `sticks3.display-spi` / `sticks3.internal-i2c` / `sticks3.uart` / `sticks3.i2s` + `services.json`）へ移行済みで、WSL 2 ARM64 Renode 上で `EvvKoyori-M5StickS3` 実機用 `firmware.bin` によるライブ E2E 試験に合格している。

### ボードと製品を組み立てる

[StickS3 の Board プロファイル](https://github.com/ThousandsOfTies/evv-board-m5sticks3/blob/47118040bfaa2a5cf884c9f8e776cbf0ace9ced1/profiles/arduino-esp32.json) と [Product の使用部品](https://github.com/ThousandsOfTies/EvvVibeRemote-M5StickS3/blob/269d60eaa80137be0ed7c4760baf75530183eab9/hardware/binding.json) から接続を解決する。表のサービス名は割当例。ファームウェアで使用する SPI ホストやピンマトリクスの設定は別途照合する。

| 基板上の接続 | D が受け持つ処理 | C が受け持つ処理 |
| --- | --- | --- |
| ボタン A＝GPIO11、B＝GPIO12 | `sticks3.gpio` の入力を仮想ピンへ反映 | GPIO Bridge が押下と解放を配線の極性に従って変換 |
| ST7789P3、MOSI＝39、SCLK＝40、CS＝41 | 対応する SPI と CS を `sticks3.display-spi` に割り当てる | 仮想 ST7789P3 がコマンドと画素データを解釈し、135×240 の表示領域を WebPanel に渡す |
| D/C＝45、RESET＝21、バックライト＝38 | 同じ SPI 接続へ `dc`、`reset` と、必要なら `backlight` を渡す。SPI のバイト列との前後関係を保持する | LCD の状態を更新する。バックライトの PWM 波形精度は v1 の保証外 |
| M5PM1、SDA＝47、SCL＝48、0x6E | 使用する場合は`sticks3.internal-i2c` のアドレス 110 へ振り分ける | 電源 IC のレジスタと読み出し値を保持する |

基板内蔵の電源 IC などは、WebPanel に表示しない場合でも SDK 初期化時に必要になることがある。Board が起動に必要な接続を宣言し、Product が可視化する部品と区別する。BLE 無線や実マイクの動作はこの 4 バスの仕様だけでは再現できない。

### ボタン A を押して表示が変わるまで

1. WebPanel のボタンが押下を GPIO Bridge へ伝える。Bridge は `sticks3.gpio` 経由で仮想 GPIO11 に対応する電気レベルを要求する。
2. ホストがエミュレータの実行キューで GPIO 入力を変更する。ファームウェアがポーリングまたは割り込みで入力を認識する。短押し、長押し、選択と確定の判断はファームウェアに残す。
3. 描画が発生すると、実機用 LCD ドライバが D/C と SPI を操作する。MCU アダプタが CS、D/C と転送バイトを確定し、`sticks3.display-spi` へ D/C とバイト列を送る。
4. 仮想 ST7789P3 が描画範囲と表示メモリを更新し、WebPanel の LCD 部品に画素を渡す。試験では同じ表示メモリを読み出す。ボタン入力から期待する絵を合成してはいけない。

### Renode への接続候補

[プラットフォーム記述](https://renode.readthedocs.io/en/latest/basic/describing_platforms.html) で SoC と接続点を組み合わせ、必要なバスごとに D の処理を実装する。以下は接続先の API を調べた結果で、特定の SoC が全操作に対応する保証はない。

| 接続点 | 変換規則 |
| --- | --- |
| [GPIO 外部制御](https://renode.readthedocs.io/en/latest/api-description/external-control.html) | 対象の GPIO モデルで入力設定・状態取得・変化通知が使えるか確認する。接続を切り替える場合は割り込みまで到達するかを試験する |
| [ISPIPeripheral](https://github.com/renode/renode-infrastructure/blob/0a631dad959c6de4b6670678eac65b76d1969ac7/src/Emulator/Main/Peripherals/SPI/ISPIPeripheral.cs) | `Transmit(byte)` はその呼び出し内で 1 バイト返す。MISO が必要なら `"read":true` で対向の応答を得る。`FinishTransmission()` が CS 解除に対応するモデルでは `{"release":true}` を送る |
| [II2CPeripheral](https://github.com/renode/renode-infrastructure/blob/0a631dad959c6de4b6670678eac65b76d1969ac7/src/Emulator/Main/Peripherals/I2C/II2CPeripheral.cs) | `Write`、`Read(count)` をバスの区切りに従って送る。`Read` は指定長のデータを得てから返す。`FinishTransmission()` が STOP を表すときだけ `{"stop":true}` に対応付ける |
| [IUART](https://github.com/renode/renode-infrastructure/blob/0a631dad959c6de4b6670678eac65b76d1969ac7/src/Emulator/Main/Peripherals/UART/IUART.cs) | ボードの送信イベントを集めて C に渡す。逆方向は受信バイトを仮想 UART へ投入する |

I²C のコールバックだけでは、反復 START、バッファ分割、NACK の区別や伝達ができない実装もある。例えば `Write` の戻り値は `void` である。必要な情報が取れない場合は SoC 側のバスモデルに接続点を追加する。未対応の区間を成功扱いにしない。QEMU 等でも、同じ情報を取り出せるアダプタを個別に用意する。

### 同期読み出しと描画速度

例えば、ある SPI 機器が 0x00 の送信に対して 0xAB を返すとする。ここでは D → C の転送に C → D が応答し、後から選択解除を通知する。接続は確立済みで、制御線のない機器を想定する。

```jsonl
{"data":[0],"read":true,"release":false}
{"data":[171]}
{"release":true}
{"ok":true}
```

- **読み出し**では、バイトを返す前に応答が必要になる。CS 解除や次の命令を待ってまとめて返信すると、CPU が次の命令に進めずデッドロックする。D の受信処理は仮想 CPU の実行に依存させない。C も WebPanel、次のクロック、別接続からの追加情報を待たない。
- **書き込み専用 LCD** では、MISO が未接続で戻り値が不要と配線で確認できる区間だけ、SoC モデルに配線で決めた未接続値を返し、MOSI をまとめて送る。例として 135×240 の RGB565 画面は 64,800 バイト。4,096 バイトずつなら画素データは最少 16 件で送れる。D/C・RESET・CS の変化、読み出し、同期点、バッファ上限で必ず送信する。最後の端数もフラッシュする。性能値は未測定。
- **仮想時刻**はエミュレータが決める。応答待ちの実時間から GPIO の長押しやセンサーの経過時間を計算しない。エミュレータが一時停止している間は新規操作を無効にする。再現試験は入力を仮想時刻でスケジュールして、実際の適用時刻を記録する。v1 は波形や命令サイクル単位の一致を保証しない。
- 高頻度の全二重転送で 1 バイトごとの IPC が律速になる場合は計測し、対応するモデルをエミュレータ内で同期実行する案も評価する。その場合も部品ロジックを再利用し、ソケット経由と同じ入力で結果を照合する。

## Linux SBC の接続例 — Orange Pi Zero 2W

現行の [EvvMyFriend のシミュレーション差分](https://github.com/ThousandsOfTies/EvvMyFriend-OrangePiZero2W/blob/82f83237e4f9adc60b9969bac92fe8b0cbf14478/hardware/simulation-overrides.csv) を適用すると、I²C は 10、画面は SPI 0 の CS 0、D/C は仮想 GPIO 16 になる。仮想 IC には用途を示すサービス名を渡す。Linux 側のバス番号はアダプタの設定で解決する。

| Linux の接続点 | v1 での変換案 |
| --- | --- |
| [gpio-sim](https://docs.kernel.org/admin-guide/gpio/gpio-sim.html) | アプリは `/dev/gpiochipN` を操作する。Bridge が直接 sysfs の `value` を読み、`pull` を変更できる。共通 GPIO サービスを使うときは D がこの操作を担当する |
| [i2c-dev](https://docs.kernel.org/i2c/dev-interface.html) 互換 CUSE | `/dev/i2c-10` の `I2C_RDWR` から同一アドレスのメッセージ列を取り出し、`orangepi.servo-i2c` の登録先へ 1 要求で送る。0x40 なら仮想 PCA9685 へ届く。読み出した列を元の各バッファへ戻す |
| [spidev](https://docs.kernel.org/spi/spidev.html) 互換 CUSE | `/dev/spidev0.0` の write や対応する `SPI_IOC_MESSAGE` を CS と設定ごとに分け、`orangepi.display-spi` の仮想 GC9A01 へ送る。D は GPIO16 を転送に同期して採取する。この構成は RESET 配線を省き、初期化済み状態から開始する |

D/C を書いた同じアプリが、SPI の同期書き込みから戻った後に D/C を変更する場合、D は書き込みの処理中に値を採取できる。別スレッドからの並行変更や短い RESET パルスでは sysfs の定期読み取りだけで順序を保証できない。必要なら GPIO と SPI を同じ順序で処理できる接続点を用意する。

## 現行実装からの移行

| 現在確認できる経路 | v1 での変更 |
| --- | --- |
| [Linux 起動処理](../embedded_workbench/linux_sim.py) が実行用ディレクトリに `hardware.sock` のパスを設定。[Web Bridge](https://github.com/ThousandsOfTies/evv-tools/blob/777194d01b6cfce940621200a26fd2b43e7facd4/targets/linux-device/runtime/web-bridge/bridge.py) が待ち受け、CUSE 側から接続する | D がバス別に TCP で待ち受け、各 C が接続する。旧 `GAR_HW_SIM_SOCK` を新規バスの接続先として流用しない |
| [I²C スタブ](https://github.com/ThousandsOfTies/evv-tools/blob/777194d01b6cfce940621200a26fd2b43e7facd4/targets/linux-device/runtime/i2c-stub/cuse_i2c.c) がアドレスごとに IC 実装を呼ぶ。LCD スタブも SPI を解釈してから画素を送る | レジスタや表示メモリを処理するコードを C に切り出し、D にはバスと制御線の処理を残す。現在のソケットへ C を追加接続するだけでは元の転送を受け取れない |
| [StickS3 の Renode 試験](renode-sticks3.md)では、WebPanel から仮想 GPIO に入力し、配布用 BIN が SPI3 に送ったデータを仮想 ST7789P3 で画素に変換する | 現行の標準出力と一時ファイルによる受け渡しを、バス別の TCP 接続に移す。ボタン入力と画面復帰を同じ手順で照合する |
| [StickS3 の WASM 用入口](https://github.com/ThousandsOfTies/EvvVibeRemote-M5StickS3/blob/269d60eaa80137be0ed7c4760baf75530183eab9/simulation/host-entry.cpp) が C++ アプリにボタン等を渡し、Node.js が LVGL の画素を提供する | 既存のアプリ試験として維持。既に描かれた画素から SPI コマンドを推定しない。実機用ファームの検証は別経路として記録する |
| [evv-tools の Renode 計画](https://github.com/ThousandsOfTies/evv-tools/blob/68930ee9da2492fb5d0b18031e4360414e465e4e/targets/esp32/renode/ROADMAP.md) ではサンプルの Xtensa ELF と UART を確認 | まず利用可能な仮想ボードでバスを検証する。対象 MCU の起動、SDK 初期化、実製品の動作確認はそれぞれ独立の到達点とする |

### 実装順の提案

1. **部品単体**。テスト用 D と仮想 PCA9685 を接続する。WebPanel を起動せず、反復 START の読み戻しと PWM 設定を確認する。
2. **Linux**。1 製品の I²C から切り替える。旧経路と新経路は同じバスについて排他選択とし、同じ入力列に対するレジスタ値と PWM を比較する。次に LCD の描画範囲・画素を比較する。
3. **MCU**。エミュレータの GPIO、UART、I²C、SPI を小さなテストファームで個別に確認する。Linux と同じ IC モデルに同じ操作を与え、返った値と最終状態を照合する。
4. **実製品**。対象ファームが起動し、使用する周辺回路が揃ってから製品シナリオを実行する。成果物のハッシュ、エミュレータの版、未再現の機能を記録する。実機との電気特性、無線、タイミングの照合は別に行う。

[前に戻る ― 移行記録](gar-product-migration.md) · [目次に戻る](../README.md#ドキュメントを読む順番) · [次へ進む ― 疑似デバイスと仮想コントローラの通信仕様案](virtual-device-protocol.md)
