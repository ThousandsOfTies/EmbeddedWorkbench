# Evv Product の実装例

Evv では、アプリと対象ボードの組み合わせごとに Product リポジトリを作ります。ここでは EvvBlink を例に、3 つの Product が同じ App を使いながら、ボードごとの配線や起動処理をどこに記述するかを見ていきます。

EvvBlink は、LED の点灯と消灯を 500 ms ごとに切り替えます。ボタンを 1 回押すと切り替え間隔が 125 ms になり、離してもう一度押すと 500 ms に戻ります。ボタンを押し続けても切り替えは 1 回です。

## 共通の動作と製品ごとの配線

次の 3 製品は [同じ版の Blink アプリ](https://github.com/ThousandsOfTies/evv-app-blink/blob/49129bbc1a342f41ec3b600ecc52386c588cf73a/include/blink.h) を使います。ボタンと LED の接続先、アプリを呼び出す処理は Product ごとに変えます。

| ボードと Product | ボタン入力 | LED 出力 | 実機用の起動処理 |
| --- | --- | --- | --- |
| ESP32 DevKit · [EvvBlink-ESP32DevKit](https://github.com/ThousandsOfTies/EvvBlink-ESP32DevKit) | GPIO 27 | GPIO 26 | Arduino の `setup()` と `loop()` |
| Waveshare RP2350-PLUS · [EvvBlink-RP2350Plus](https://github.com/ThousandsOfTies/EvvBlink-RP2350Plus) | GP14 | GP15 | Pico SDK の `main()` |
| Luckfox Lyra Plus · [EvvBlink-LyraPlus](https://github.com/ThousandsOfTies/EvvBlink-LyraPlus) | 物理ピン 20 | 物理ピン 19 | Linux の `main()` で GPIO チップを選択 |

Lyra Plus の番号はヘッダー上の位置です。Board の定義で、物理ピン 20 と 19 がそれぞれ `gpiochip0` のライン 2 と 3 に対応します。

## Product の中をたどる

```text
EvvBlink-*/
├── product.json              使用する部品とビルド・試験手順
├── hardware/connections.csv  ボタン、抵抗、LED の配線
├── src/main.cpp              この製品の入出力と App の接続
└── repos/                    Git サブモジュール
    ├── app/                  共通の点滅処理と押下判定
    ├── board/                ボードの端子定義と入出力処理
    └── tools/                共有ツール
```

1. `product.json` で App・Board・Tools の参照先を選び、Git サブモジュールで各リポジトリの版を固定します。
2. ビルド時に `hardware/connections.csv` と Board の定義からピン設定を生成します。
3. `src/main.cpp` がボタンの状態と時刻を `Blink::update()` に渡します。出力が変わると LED に反映し、間隔が変わるとログに記録します。

たとえば、点滅間隔を全製品で変えるなら共通の App を修正し、各 Product のrepos/appの版を更新します。1 製品だけ LED の接続先を変えるなら、その Product の配線 CSV を変更します。

## 何をビルドして試すか

[Go 単体版](setup.md)では `evv sim list` で選択肢を確認できます。下記の検証・ビルド・起動には[従来版](python-cli.md)を使います。各 Product の README に従って SDK やコンパイラを用意し、Product のルートで操作します。

| 操作 | コマンド |
| --- | --- |
| 構成や配線を確認する | `evv product validate` |
| 実機向けにビルドする | `evv product build` |
| 選べるシミュレーターを調べる | `evv sim list` |
| 仮想環境向けにビルドする（既定は `local`） | `evv sim build` |

上の 3 製品の Linux / WSL 向け GPIO 試験では、同じ `src/main.cpp` と App に Linux 用の I/O 処理を組み合わせ、**ホスト用の実行ファイルを別に作ります**。ボタン操作と LED の応答を確認できます。実機用の配布物をそのまま使う例は [Raspberry Pi 5 版 Blink](openvmm.md) と [StickS3](renode-sticks3.md) を参照してください。

仮想 GPIO を用意した専用の Linux 環境で、次の順に実行します。

```sh
evv sim start
evv sim status
evv sim test
evv sim logs
evv sim stop
```

前面で起動するときは `start` の代わりに `evv sim run` を使います。製品別の準備と試験結果は[移行記録](gar-product-migration.md)にまとめています。

[前に戻る ― 何をする作業台か](overview.md) · [目次に戻る](../README.md#ドキュメントを読む順番) · [次へ進む ― Evv の導入手順](setup.md)
