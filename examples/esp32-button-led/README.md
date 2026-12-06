# ESP32 のボタンと LED

起動時は消灯し、ボタンを押すたびに点灯と消灯が切り替わります。押し続けても切り替えは１回です。配線は [`hardware/connections.csv`](hardware/connections.csv) に記述します。CSV がなければビルドは止まります。CSV に記載した接続から ESP32 のピン設定、Wokwi の `diagram.json`、ボタン試験を生成します。配線途中でもビルドでき、GPIO が未割り当ての入出力は無効になります。実機には Wokwi で試したファームウェアを書き込みます。

| 配線 | ボタン | LED |
| --- | --- | --- |
| Wokwi と ESP32 DevKit 共通 | GPIO 27 | GPIO 26 |

## Wokwi で試す

PlatformIO Core を用意します。Python の仮想環境に入れる場合は、ESP32 のバイナリ生成に使う esptool も含めて `python -m pip install platformio esptool==4.11.0` を実行します。

このディレクトリで `pio run -e esp32_devkit` を実行し、成功してから Wokwi を起動します。VS Code でこのディレクトリを開き、Wokwi 拡張機能の `Wokwi: Start Simulator` を選びます。仮想ボタンを押すと LED が切り替わり、シリアルに `LED ON`／`LED OFF` が出ます。

Wokwi CLI と CI トークンがある環境では、`wokwi-cli . --scenario button.test.yaml --timeout 15000` で、押下・長押し・解放・再押下と LED の GPIO を確認できます。

## 実機で試す

ESP32 DevKit（PlatformIO の `esp32dev`）を `diagram.json` と同じように配線します。電源を外し、ボタンは GPIO 27 と GND の間につなぎます。LED は GPIO 26 → 330 Ω の抵抗 → LED のアノードとつなぎ、カソードを GND に接続します。書き込み前に基板とシリアルポートを確認してください。

```console
pio run -e esp32_devkit -t upload --upload-port COM5
pio device monitor --port COM5 --baud 115200
```

`COM5` は実機のポートに置き換えます。Wokwi で確認したあと、ソースや設定を変更せずに書き込み、同じ順に２回押して LED とログを確認します。配線を変更するときは CSV を編集してビルドし、生成された回路で検証してから実機に反映します。
