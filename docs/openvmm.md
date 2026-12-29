# OpenVMM で Linux SBC を動かす

Windows ARM64 の PC で、製品ごとに Linux を起動するための Simulator です。**当面の Linux SBC Product の OK 条件は、WSL 2（`local`）と OpenVMM（`--simulator openvmm`）の両方で確認が取れること**です。

| Product | `openvmm` プロファイル | `openvmm` で起動する構成 | WebPanel |
| --- | --- | --- | --- |
| EvvBlink-RPI5 | `blink` | VM 1 台。Pi 5 用の AArch64 ELF をそのまま実行 | [ボタンと LED](http://127.0.0.1:8791/) |
| EvvBlink-OrangePiZero2W | `blink-orangepi-zero2w` | VM 1 台。Orange Pi Zero 2W 用の AArch64 ELF をそのまま実行 | [ボタンと LED](http://127.0.0.1:8802/) |
| EvvBlink-OrangePiZero3W | `blink-orangepi-zero3w` | VM 1 台。Orange Pi Zero 3W 用の AArch64 ELF をそのまま実行 | [ボタンと LED](http://127.0.0.1:8803/) |
| EvvBlink-LyraPlus | `blink-lyra-plus` | VM 1 台。ARM64 シミュレーションビルドを実行（実機は ARMv7） | [ボタンと LED](http://127.0.0.1:8812/) |
| EvvServoPet-IMX91S | `servopet-imx91s` | VM 1 台。CUSE I²C（PCA9685）+ `gar-servoctl` | [サーボ制御](http://127.0.0.1:8768/) |
| EvvServoPet-Lyra | `servopet-lyra` | VM 1 台。CUSE I²C（PCA9685）+ ARM64 シミュレーションビルド（実機は ARMv7） | [サーボ制御](http://127.0.0.1:8767/) |
| EvvMyFriend-OrangePiZero2W | `myfriend-orangepi-zero2w` | VM 1 台。gpio-sim + CUSE SPI/I²C + Node 顔アプリ + ボディ制御（ARM64 配布バンドル） | [顔・ボディ](http://127.0.0.1:8793/) |
| EvvMyFriend-LyraZeroW | `myfriend-lyra-zero-w` | VM 1 台。gpio-sim + CUSE SPI + Node 顔アプリ（ARM64 シミュレーションビルド） | [顔・ロータリー](http://127.0.0.1:8794/) |
| EvvStreamTx-RPI5 | `stream-tx` | TX と RX の 2 台。TX は製品の Python アプリからテスト映像を配信 | [送信](http://127.0.0.1:8796/) |
| EvvStreamRx-Lyra | `stream-rx` | 同じ 2 台。RX は製品の C++ ソースを ARM64 用にビルド | [受信 LCD](http://127.0.0.1:8797/) |

**Stream は TX と RX で 1 組です。** どちらのディレクトリからでも同じ組を起動・確認・停止します。両方で起動コマンドを実行する必要はありません。別の PC や物理 LAN への接続は不要です。

## イメージが用意されている場合

Windows の PowerShell で、対象の Product ディレクトリから実行します。OpenVMM の起動と管理には[従来版](python-cli.md)を使います。最初に `..\EmbeddedWorkbench\.venv\Scripts\Activate.ps1` を実行するか、`evv` を `..\EmbeddedWorkbench\.venv\Scripts\evv.exe` に置き換えます。

```powershell
evv sim list
evv sim start --simulator openvmm
evv sim status --simulator openvmm
evv sim logs --simulator openvmm
evv sim test --simulator openvmm
```

`start` はバックグラウンドで起動します。前面で動かすには `start` の代わりに `run` を使い、Ctrl+C で終了します。ブラウザーから上の WebPanel を開いて操作できます。試験後、バックグラウンドの VM は次のコマンドで停止します。

```powershell
evv sim stop --simulator openvmm
```

- `list` は Product が対応する選択肢を表示します。実行ファイルやイメージの有無は起動時に検査します。
- 選択はコマンドごとに行います。省略時は従来の `local` です。OpenVMM を停止する際も指定してください。ローカル版と OpenVMM 版は同じ WebPanel ポートを使うため、同じ製品を同時に起動できません。
- 起動済みのイメージからの実行に WSL は不要です。ゲストの書き込みはメモリ上にあり、停止すると消えます。ホスト側のログは残ります。

## 試験の内容

**Blink** は WebPanel のタクトスイッチから `gpio-sim` 経由でアプリへ入力します。LED の反転間隔が 500 ms と 125 ms の間で切り替わります。`test` は初期状態からボタン操作と長押しを確認します。手動操作で周期が変わっている場合は 500 ms に戻してから実行します。製品の SHA-256 とゲスト内の ELF を照合します。

**Stream** は TX と RX に同じカーネルファイルを渡し、それぞれ独立したカーネルとファイルシステムで動かします。各ゲストの TAP をホスト上の中継処理で接続します。探索と制御には UDP 5601、映像には UDP 5600 を使います。

```text
TX VM  192.168.77.1   ── 仮想 Ethernet ──   192.168.77.2  RX VM
テスト映像 → MJPEG/RTP                           デコード → 仮想 LCD
     ↓                                               ↓
  WebPanel :8796                                 WebPanel :8797
```

`test` は受信先の登録、RTP、受信デコード数、液晶の更新数、WebPanel の画素の変化を確認します。送信 VM だけを一度止め、受信 VM の起動を維持したまま映像が復帰するかも試せます。次の操作は映像が一時的に途切れます。

```powershell
evv sim test --simulator openvmm -- --interrupt
```

Lyra 実機は ARMv7 です。RX は同じソースから作った ARM64 シミュレーション版なので、実機配布物のバイナリ同一性は確認できません。実カメラ、物理配線、長時間の連続運転、フレーム精度も別途確認が要ります。

## 初回の準備と変更後の再ビルド

検証した構成は Snapdragon X Plus、Windows 11 ARM64、Windows Hypervisor Platform、Windows 版 Python 3.12、WSL 2 の Debian 13 ARM64 です。Windows の Python は 3.11 以上を使います。次のように必要なリポジトリと実行資材を並べます。製品はサブモジュールも取得してください。

```text
EW/
├── EmbeddedWorkbench/
├── EvvBlink-RPI5/             # Blink を使う場合
├── EvvStreamTx-RPI5/          # Stream は両方必要
├── EvvStreamRx-Lyra/
├── wsl-kernel/Image           # ARM64 Linux、gpio-sim 対応
└── openvmm-test/
    ├── openvmm.exe            # Windows ARM64
    ├── blink/                 # build で生成
    └── stream/                # build で生成
```

実行ファイル、カーネル、生成済みの initramfs はリポジトリに含めていません。検証に使った [Microsoft OpenVMM のビルド](https://github.com/microsoft/openvmm/actions/runs/50183106270) は `aarch64-windows-openvmm` です。起動時に OpenVMM と独自カーネルの SHA-256 を [runtime.py](../embedded_workbench/openvmm/runtime.py) の値と照合します。別のビルドを使うには互換性の再確認とハッシュの更新が必要です。この PC で準備済みの環境を使う場合、これらの再取得は不要です。

Windows 側の従来版 CLI は EW 直下で次のように準備できます。

```powershell
python.exe -m venv .\EmbeddedWorkbench\.venv
.\EmbeddedWorkbench\.venv\Scripts\python.exe -m pip install -e .\EmbeddedWorkbench
```

イメージの作成には WSL 側の Python 3.13、iproute2、aiohttp と Linux の `gen_init_cpio`（既定では `~/build/wsl-gpio/usr/gen_init_cpio`）を使います。Stream にはカーネルに一致する `tun`・`cuse` モジュール、GStreamer と開発ヘッダー、GI、FUSE 3 開発ヘッダー、python3-spidev、python-periphery、DejaVu フォントとネイティブビルド環境も必要です。詳細は [Blink のビルダー](../embedded_workbench/openvmm/build_blink.py) と [Stream のビルダー](../embedded_workbench/openvmm/build_stream.py) を参照してください。

標準の場所にない場合は、WSL のビルダープロセスに `GEN_INIT_CPIO`（実行ファイル）や `EVV_PERIPHERY`（`periphery/__init__.py` を含むディレクトリ）を渡します。PowerShell で Linux 側のパスを指定する場合は、渡す変数名を `WSLENV` に追加します。

1. Blink の場合は先に Linux / WSL で `evv product build` を実行し、`.evv/blink`、チェックサム、配線 CSV を用意します。OpenVMM のビルダーはこの実行ファイルを再コンパイルしません。
2. 対象の VM を停止します。Windows 側で対象の Product に移り、次を実行します。Stream は 1 回で両方のイメージを作成します。受信側の実機は ARMv7 なので、VM 用に ARM64 版をビルドします。

```powershell
evv sim build --simulator openvmm
evv sim start --simulator openvmm
evv sim test --simulator openvmm
```

既定の WSL ディストリビューション名は `Debian` で、PowerShell の `$env:EVV_WSL_DISTRO` で指定できます。資材ディレクトリを変更するときは、Product と同じ親ディレクトリにあるフォルダーの絶対パスを `$env:EVV_OPENVMM_HOME` に設定し、ビルドから停止まで同じ設定を使用します。

## Product 側の宣言

`product.json` の `evv.simulator` は既存の `local` 用です。追加の選択肢は `evv.simulators.openvmm.profile` で宣言します。対応する値は上の表の 10 プロファイル（`blink`、`blink-orangepi-zero2w`、`blink-orangepi-zero3w`、`blink-lyra-plus`、`servopet-imx91s`、`servopet-lyra`、`myfriend-orangepi-zero2w`、`myfriend-lyra-zero-w`、`stream-tx`、`stream-rx`）です。起動や仮想 LAN の制御は [Embedded Workbench 側](../embedded_workbench/openvmm/) に集約しています。別の Product で使う場合は、その製品に合うゲスト構成と試験の追加が必要です。

## トラブル時

- イメージの作成時に `Wsl/Service/CreateInstance/CreateVm/ERROR_TIMEOUT` が出た場合、PowerShell の `wsl.exe -d Debian --exec uname -m` で WSL 自体が起動できるか確認します。`aarch64` と表示されたらビルドを再試行します。準備済みイメージの起動・停止に WSL は使いません。
- 起動に失敗したら `openvmm-test/<blink または stream>/launcher.log` と `logs/<起動時刻>/` を確認します。入力やイメージのハッシュが変わった場合は、該当する成果物を確認してから再ビルドします。
- ポート競合時は同じ製品の既存セッションを確認します。Stream では WebPanel のほかに中継用の TCP 8896・8897 もループバックで使用します。
- `status` が返っても LCD が止まることがあります。長時間稼働していた環境で一時的に受信デコードが止まり、その後復帰した例があります。`test` と `stream/logs/<起動時刻>/lan.json`・`stream-test.json` で、送信・受信・表示のどこまで更新が進んだかを確認します。

[前に戻る ― 接続先を名前で指定する](service-registry.md) · [目次に戻る](../README.md#ドキュメントを読む順番) · [次へ進む ― StickS3 のバイナリ透過シミュレーション](renode-sticks3.md)
