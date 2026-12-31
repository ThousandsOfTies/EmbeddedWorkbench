# Evv Bridge の TCP 接続（廃止・履歴記録）

> [!WARNING]
> **廃止（履歴記録）：** 単一 Bridge + `type` 振り分け方式（EVV/2）は検討段階の試作であり、[通信仕様 v1](virtual-device-protocol.md)（バス別 TCP JSON Lines ＋ 共通仮想 IC 分離）へ一本化した。新規実装・改修には `embedded_workbench.vbus` を使用すること。

EvvKoyori-M5StickS3 の作業コピーでは、シミュレータを切り替えても同じ Bridge と HTTP API を使えます。1 セッションにつき次の 3 経路から 1 つを選びます。Blink と RV32IMC 導入キットも EVV/2 に対応しています。Koyori は Python、Blink は Node.js で Bridge を実装し、ボタン操作と状態取得の HTTP API を共通化しています。

```text
Renode   ── 内蔵アダプター ──┐
QEMU     ── serial_adapter ──┼── TCP/IP (JSON Lines, EVV/2) ⇄ Evv Bridge ⇄ HTTP ⇄ WebPanel
Linux VM ── serial_adapter ──┘
```

## どこで何を処理するか

以下のパスは Koyori の Product 直下が基準です。共通コードの起点を `repos/tools/simulation/` とします。

| 担当 | 実装と役割 |
| --- | --- |
| Product | `simulate.py` が実行環境を選び、`simulation/server.py` が基板、セッション、`panel/` の画面を組み合わせる |
| Board | `repos/board/simulation/renode/board.json` と基板プロファイルがデバイスと端子を指定する |
| Renode | 共通コードの `renode/bridge/session.py` が起動と終了を管理し、`renode/soc/esp32s3/S3.cs` が仮想周辺機器の入出力を TCP に変換する |
| QEMU・Linux VM | `serial_adapter.py` がホストに転送されたシリアルと EVV/2 を相互変換する。ゲストは通常のシリアルを使う |
| Evv Bridge | `evv_wire.py` が JSON Lines を読み書きし、`evv_bridge.py` が接続と状態を管理する。`evv_http.py` が WebPanel の要求に応える |
| WebPanel | ブラウザーで入力を受け、画面や受信行を表示する。Koyori は Web Audio で再生する |

たとえば A ボタンを押すと、ブラウザーが `POST /api/button` を送り、Bridge が押下時間を含む `button` メッセージを送ります。Renode が GPIO11 の入力を変え、実機用ファームウェアがボタンを読み取って発話します。I²S の送信 DMA から取り出した PCM は `audio` メッセージで戻り、ブラウザーが `GET /api/pcm?0` などで取得します。数字はバイト位置です。画面は SPI のコマンドとデータから復元し、`GET /api/frame` で取得します。

## 接続と EVV/2

アダプターはループバックで待ち受け、Bridge が接続します。Renode は起動時に標準出力で `EVV LISTEN <port>` を通知します。WSLC では両者が同じコンテナ内で通信し、Windows 側には WebPanel の HTTP ポート（既定 8836）を公開します。ゲストへの TCP スタック追加は不要です。

UTF-8 の JSON オブジェクトを 1 行ずつ送り、LF で区切ります。長さヘッダーはありません。文字列中の改行は JSON のエスケープを使います。TCP の受信単位にかかわらず、改行まで待ってから解析します。アダプターが最初に `hello` を送ります。

```jsonl
{"type":"hello","version":"EVV/2"}
{"type":"ready"}
{"type":"button","seq":1,"key":"A","ms":140}
{"type":"gpio","seq":1,"key":"A","edge":"down"}
{"type":"gpio","seq":1,"key":"A","edge":"up"}
{"type":"serial","data":"こんにちは、こよりです。\n"}
{"type":"spi","dc":0,"base64":"LA=="}
{"type":"audio","base64":"AAAAAA=="}
```

| 方向 | type | 内容 |
| --- | --- | --- |
| アダプター → Bridge | hello、ready | バージョン通知と実行通知。シリアル専用では接続時に 1 回ずつ送信 |
| Bridge → アダプター | button | 連番 seq、キー key、押下時間 ms（120～2000） |
| アダプター → Bridge | gpio | seq、key、接点の変化 edge（down または up） |
| 双方向 | serial | UTF-8 文字列 data またはバイナリの base64。パネルから送る文字列には末尾に LF を付加 |
| アダプター → Bridge | spi、pwm | spi は dc（0 がコマンド、1 がデータ）と base64、pwm は duty |
| アダプター → Bridge | audio | base64 に PCM を格納。Koyori は 24 kHz、符号付き 16 bit、リトルエンディアン、ステレオ |
| アダプター → Bridge | trace、error | トレース名 name、エラー内容 message |

改行を除く 1 行の上限は Bridge 受信時 2 MiB、アダプター受信時 32 KiB です。デコード後のデータ上限はそれぞれ 1 MiB と 4 KiB です。旧 EVV/1 との自動切り替えはありません。アダプターと Bridge を一緒に更新し、起動済みのセッションを再起動してください。

`GET /api/state` の `protocol`（EVV/2）、`transport`、`adapter_port`、`ready`、`error` で接続と起動状態を確認します。シリアル専用の ready は接続成立を示します。ゲストの動作は応答内容で確認します。RV32IMC の接続時にはトークンを使います。通信は暗号化していないため、接続先は同一ホスト内に限定します。

## Blink と RV32IMC 導入キット

Koyori と Blink は `GET /api/state` で `transport`、`protocol`、`adapter_port`、`ready`、`error`、`sent`、`received`、`contact` を返します。操作はどちらも `POST /api/button`（Content-Type は application/json）です。キーは Koyori が `A` と `B`、Blink が `button` です。Blink の旧パス `/api/button/press` と line、duration_ms を使うクライアントは次の形式へ変更します。

```json
{"key":"button","ms":180}
```

Blink の Node.js Bridge が Renode のループバック TCP ポートへ接続します。RV32IMC 版の hello は `"auth":"token"` を含みます。このときだけ Bridge が起動時に生成したセッション用トークンを auth で返します。実際のトークンはログや配布物に残しません。次は両方向の通信例です。

```jsonl
{"type":"hello","version":"EVV/2","auth":"token"}
{"type":"auth","token":"<session-token>"}
{"type":"ready"}
{"type":"button","seq":1,"key":"button","ms":180}
{"type":"gpio","seq":1,"key":"button","edge":"down"}
{"type":"led","key":"led","value":true,"interval":125}
{"type":"gpio","seq":1,"key":"button","edge":"up"}
```

`led` は LED または周期の変化時に送ります。interval はミリ秒です。Blink は同時に 1 回の押下を受け付け、処理中の追加要求には HTTP 409 を返します。配線と画面は Product、ボタンの判定と周期変更は RV32IMC ファームウェアが担当します。

汎用キットの `link.submit` は EVV/2 の拡張メッセージ request（seq、command、base64）、result（seq、state、detail、output、base64）、cancel（seq）を使います。仮想メモリーの mailbox と従来のコールバックの packet は内部でのみ使い、TCP には JSON Lines を流します。

## 確認した範囲

| 実行環境 | 確認結果 |
| --- | --- |
| Renode と StickS3 | 実機用 BIN を変更せず起動。WebPanel で A・B ボタン、文章入力、液晶表示、音声再生を確認 |
| Renode と Blink | Node.js Bridge と Koyori の Python Bridge の両方で 500 → 125 → 500 ms の切り替えと接点を確認。Renode 用 ELF は移行前と同一 |
| QEMU virt | ARM64 ベアメタル試験コードが PL011 経由で `probe` を返した |
| QEMU virt 上の Linux VM | Debian ARM64 カーネルと試験用 init が `VM:probe` を返した |

QEMU と Linux VM の 2 件は `POST /api/serial` と状態取得による往復試験です。StickS3 の BIN、液晶、音声、GPIO はこの 2 経路では未確認です。再試験は Product の `BUILD.md` と `repos/tools/simulation/README.md` を参照してください。シリアル用の再現スクリプトは `repos/tools/simulation/tests/qemu-smoke.sh` です。

## 次の Product に適用するとき

1. [実機用バイナリを優先する手順](concept.md#renode-にボードがないときの優先順位)に従い、指定基板の SoC、ROM、配線、周辺機器と CPU 命令の対応を調べます。足りない箇所をモデルや tlib で補えるか検討します。
2. シリアルだけで試験できる場合は既存のアダプターを使います。GPIO や画面が必要なら、シミュレータ側でどの信号を観測・操作できるか確認し、アダプターとデバイスモデルを追加します。
3. 実機用と同じ成果物を使えたか、別ビルドが必要だったか、WebPanel から確認した入出力と未確認の項目を Product に記録します。

[バス別の JSON Lines 仕様案](virtual-device-protocol.md) と [仮想コントローラの分離案](virtual-board-adapters.md) は別の設計です。どちらも JSON Lines を使いますが、EVV/2 は 1 接続に複数の入出力を載せ、バス別の仕様案とはメッセージ形式が異なります。
