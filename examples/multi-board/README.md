# 同じ LED アプリを３つのボードで動かす

LED は起動時に 500 ms ごとに反転します。ボタンを押すたびに 125 ms と 500 ms を切り替え、変更をシリアルに表示します。長押しは１回の操作として扱います。

| 生成される Product リポジトリ | ボード | ボード側の I/O | ボタン | LED |
| --- | --- | --- | --- | --- |
| `EvvBlink-ESP32DevKit` | ESP32 DevKit | Arduino | GPIO 27 | GPIO 26 |
| `EvvBlink-RP2350Plus` | Waveshare RP2350-PLUS | Pico SDK（Cortex-M33） | GP14 | GP15 |
| `EvvBlink-LyraPlus` | Luckfox Lyra Plus | Linux GPIO | `gpiochip0` の line 2（ヘッダー 20） | line 3（ヘッダー 19） |

App・Board・Product は独立したリポジトリで、既定ブランチはそれぞれ `main` です。点滅とボタン操作のコードは共通の `evv-app-blink` リポジトリに置きます。各 Product はその同じコミットを `repos/app/` に、使うボードリポジトリを `repos/board/` にサブモジュールとして取り込みます。`product.json` で両方を選び、`hardware/connections.csv` でアプリの入出力をボードの GPIO につなぎます。

共通 App は `include/blink.h` と `include/button_led.h` の標準 C++ ヘッダーで、点滅とログ文言を定義します。生成される各 Product の `src/main.cpp` は Arduino・Pico SDK・Linux のいずれかの起動処理と、Active-Low のボタン入力を担当します。`build.py` は配線 CSV から `.evv/pins.h` を生成し、Board の `board_io.h` と App のヘッダーを使って `src/main.cpp` をビルドします。

## ローカルに Product を作る

この例では、付属の `create_demo.py` で 3 つの Product をまとめて作成します。Git と Python 3.11 以降を用意し、Embedded Workbench のルートで実行します。Windows で[従来の Python 版](../../docs/python-cli.md)を導入済みなら、`python` に `./.venv/Scripts/python.exe` を使えます。

```powershell
python examples/multi-board/create_demo.py build/multi-board-rp2350
git -C build/multi-board-rp2350/EvvBlink-ESP32DevKit branch --show-current
git -C build/multi-board-rp2350/EvvBlink-ESP32DevKit submodule status
```

出力先に、共通 App、３つの Board、３つの Product が別々のリポジトリとして並びます。上の確認コマンドは Product の現在のブランチと、参照する App・Board のコミットを表示します。`EvvBlink-ESP32C3DevKitM` も作る場合は、生成時に `--include-esp32-c3` を指定します。

## ビルドする

### ESP32 DevKit

```powershell
python -m pip install . platformio esptool==4.11.0
python build/multi-board-rp2350/EvvBlink-ESP32DevKit/build.py
```

### RP2350-PLUS と Luckfox Lyra Plus

Linux または WSL 上の Embedded Workbench のルートで実行します。RP2350-PLUS 用に CMake、Ninja、Arm の `arm-none-eabi` ツールチェーン、Lyra Plus 用に `arm-linux-gnueabihf-g++` を PATH に用意します。Lyra Plus の別のクロスコンパイラを使う場合は環境変数 `CXX` で実行ファイルを指定できます。

Lyra Plus のビルドには GPIO キャラクターデバイス API v2 の `linux/gpio.h` が必要です。クロスコンパイラ付属のヘッダーが古い場合は、対応する Linux UAPI ヘッダーを用意します。

```bash
python3 -m venv build/venv-linux
build/venv-linux/bin/python -m pip install .
git clone --depth 1 --branch 2.2.0 https://github.com/raspberrypi/pico-sdk.git build/pico-sdk
export PICO_SDK_PATH="$(realpath build/pico-sdk)"
build/venv-linux/bin/python build/multi-board-rp2350/EvvBlink-RP2350Plus/build.py --flash-mb 4
build/venv-linux/bin/python build/multi-board-rp2350/EvvBlink-LyraPlus/build.py
```

RP2350-PLUS は手元の製品に合わせて `--flash-mb 4` または `--flash-mb 16` を指定します。UF2 は RP2350-PLUS Product の `.evv/pico-4mb/blink.uf2` または `.evv/pico-16mb/blink.uf2` に、Lyra Plus の Linux 実行ファイルは Lyra Plus Product の `.evv/blink` に生成されます。[Waveshare の RP2350-PLUS 資料](https://www.waveshare.com/wiki/RP2350-Plus)

## 仮想回路と実機で使う

`build.py` は配線 CSV から GPIO 設定を生成します。ESP32 と RP2350-PLUS は同じ CSV から Wokwi の回路図も作ります。ビルド済みの Product フォルダを VS Code で開き、`Wokwi: Start Simulator` を選びます。RP2350-PLUS の仮想回路は GP14、GP15、UART が対応する Pico 2 モデルを使います。各ボードとも、ボタンを押すとシリアルに `Blink interval: 125 ms` または `Blink interval: 500 ms` が出ます。[Wokwi の Pico 2 モデル](https://docs.wokwi.com/parts/board-pi-pico-2)

実機では、ボタンを表の GPIO と GND の間につなぎます。LED は GPIO → 330 Ω の抵抗 → LED のアノード、カソード → GND と配線します。

- ESP32 は適切な COM ポートを指定して `build.py --upload-port COM5` で書き込みます。
- RP2350-PLUS は BOOTSEL で起動し、マウントされたドライブに UF2 をコピーします。ログは GP0 の UART 出力で確認できます。[Waveshare の書き込み手順](https://www.waveshare.com/wiki/RP2350-Plus)
- Lyra Plus は `.evv/blink` を実機に転送し、GPIO にアクセスできるユーザーで実行します。ビルド時にボードプロファイルで指定した GPIO チップを使います。[Luckfox Lyra Plus の GPIO 資料](https://wiki.luckfox.com/Luckfox-Lyra/Luckfox-Lyra-Plus/GPIO/)
