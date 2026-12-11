# Snapdragon 機で Embedded Workbench の開発を再開する

Embedded Workbench は Gapless Agent Runtime（GAR）のリファクタリングプロジェクトです。最初に引き継ぐのは、**実機の代わりに WebPanel の部品を触り、組み込み Linux アプリが返した結果をその場で見られること**です。たとえば仮想ボタンを押すと、アプリが GPIO 入力を読み、出力を変え、パネルの LED の点滅速度が変わります。ボタンの押し方とアプリからの応答の両方を確かめられます。[コンセプトと対象範囲](concept.md)

## どこまで動いているか

| 状態 | 内容 |
| --- | --- |
| GAR で実測済み | 2026-12-05 に Snapdragon の Arm64 WSL 2 で、ブラウザ → Bridge → `gpio-sim` → AArch64 の C アプリ → GPIO 出力 → ブラウザ、の往復を確認。対象は GAR の `gpio_led_button`。 |
| Embedded Workbench にあるもの | `evv product validate` と `evv product build`、共通 Blink App、配線 CSV を使う Product の例。`evv test -- <command>` は指定したローカルコマンドを実行する。 |
| 次に通す経路 | Pi 5 向け Blink Product を構成し、`evv` から WebPanel を起動・終了できるようにする。Arm64 WSL 2 と Pi 5 で同じ Blink 実行ファイルを動かすところまでが次の実証。 |

## どの資産をどう使うか

| 資産 | 使いどころ |
| --- | --- |
| [GAR の Arm64 WSL 2 実測記録](https://github.com/ThousandsOfTies/GaplessAgentRuntime/blob/549bb3b8f45a6e33f9c81d6131af084cde1e03ad/docs/10_WINDOWS_ARM64_SIM_HOST_REPORT.md) | Snapdragon 機に戻ったときの出発点。使ったカーネル、SSH 接続、GPIO、アプリのログ、当時の制約を照合できる。 |
| [共通 Blink App](https://github.com/ThousandsOfTies/evv-app-blink/blob/49129bbc1a342f41ec3b600ecc52386c588cf73a/include/blink.h)・[Linux Product の構成例](https://github.com/ThousandsOfTies/EvvBlink-LyraPlus/tree/07cf1427580c90e1d21250f8dc7c6480dcef6375) | 点滅と押下判定は App を再利用する。Lyra 版は `product.json`、配線 CSV、Linux の起動処理を読む見本。Pi 5 用の端子とコンパイラは次の Board 定義から選ぶ。 |
| [Pi 5 の Board プロファイル](https://github.com/ThousandsOfTies/gar-board-raspberry-pi-5/blob/19c4d6edd8df5de02a49bbd2f7defe8211c23a0e/profiles/raspberry-pi-os-arm64.json) | 64bit OS、ABI、RP1 の GPIO ラインとヘッダー物理ピンの対応を確認する。たとえば line 17 は物理ピン 11。実際にどの部品をどこへつなぐかは Product の `hardware/connections.csv` が持つ。 |
| [WebPanel の共通部品](https://github.com/ThousandsOfTies/gar-tools/tree/724d6c570dbceb945c29a2c964123d7b375dd96c/web-simulator)・[Linux Web Bridge](https://github.com/ThousandsOfTies/gar-tools/tree/724d6c570dbceb945c29a2c964123d7b375dd96c/targets/linux-device/runtime/web-bridge) | 部品を追加する前に共通部品と設計方針を確認する。操作と外観は部品が持ち、配線への割り当ては Product に置く。Bridge を通じてアプリの出力を画面に戻す。 |
| [Pi 5 用 StreamTx のパネル](https://github.com/ThousandsOfTies/EvvStreamTx-RPI5/tree/2923298e1179cf7a29c2e904b0aac944b065507d/panel) | 次の製品例。ノブの操作を Bridge へ渡し、アプリが液晶に書いた画素を受け取って表示する。`index.html` で部品の構成、`studio.js` で往復の接続を読める。 |

## Snapdragon 機で最初に行うこと

1. **作業台を取得する。** 新規環境では PowerShell で以下を実行する。既存のチェックアウトがある場合は、その作業ツリーの変更を確認して `main` の資料を取り込む。最後のコマンドで現在の Product 操作を確認できる。

   ```powershell
   git clone https://github.com/ThousandsOfTies/EmbeddedWorkbench.git
   cd EmbeddedWorkbench
   py -3 -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -e .
   .\.venv\Scripts\evv.exe product --help
   ```

   Python は 3.11 以上を使用する。別リポジトリの Product を試す場合は、`git clone --recurse-submodules` で取得すると、その Product が指定した App・Board・tools の版が揃う。

2. **以前の GAR の動作を再確認する。** PowerShell の `wsl -l -v` で使うディストリビューションを確認し、その Linux シェルで `uname -m` が `aarch64` を返すことと、`uname -r` のカーネル名を確認する。以前使った GAR のワークスペースで `gar sim gpio check` を実行し、上の実測記録に沿って C サンプルを動かす。設定が残っていない場合は [GAR の初期設定](https://github.com/ThousandsOfTies/GaplessAgentRuntime/blob/104ea386380212ce1a8174291c0fd678cc3feb6d/docs/00_ZERO_TO_TARGET_TUTORIAL.md)から始める。

   パネルの GPIO 17 を操作し、アプリのログと GPIO 18 の LED の両方が応答すれば、移行前の基準を再現できた。入力が届かないときは、実測時にも問題になったカーネルの `CONFIG_GPIO_SIM` と、`/dev/gpiochip0` がキャラクターデバイスかを先に確認する。

3. **Pi 5 用 Blink を同じ経路に載せる。** 共通 App と Pi 5 の Board を参照する Product に配線を定義する。Linux のビルド・起動処理は Lyra 版を手掛かりに、Pi 5 のプロファイルに合わせる。WebPanel のボタンから仮想入力線へ、アプリの出力線から LED 部品へ接続し、`evv` からこの環境を起動・終了する入口を実装する。

## 最初の移行の完了条件

- **WebPanel で操作できる。** Blink の出力反転間隔は開始時 500 ms。ボタンを一度押すと 125 ms、離してもう一度押すと 500 ms に戻る。長押しは一回として扱う。アプリのログと、仮想 GPIO 出力に基づく LED 表示で確認する。
- **同じ試験を繰り返せる。** 手で押したのと同じ入力線へ試験からも押下・解放を送り、アプリの出力を観測する。終了・再起動後にも同じ初期状態から試せる。
- **実機へ渡した成果物を追える。** Arm64 WSL 2 と Pi 5 で実行した Blink の SHA-256 を記録し、実機のボタンと LED でも反転間隔の切り替えを確認する。

次は StreamTx のノブと液晶を通し、二つの Product で共通になった処理を作業台へ移す。カメラ入力に必要な `v4l2loopback` は過去の WSL 検証時には見つからなかったため、映像を扱う段階で環境を確認する。NXP の FRDM-IMX91S は、Pi 5 固有の前提が実装に残っていないかを調べるために使う。MCU を扱う場合は、配線を既存シミュレータに渡す [ESP32 と Wokwi の例](../examples/esp32-button-led/README.md)を参照できる。
