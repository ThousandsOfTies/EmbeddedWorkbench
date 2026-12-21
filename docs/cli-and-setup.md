# 人と AI が共通で使うコマンドと Evv の配布構想

**Product リポジトリを開くと、人も AI も同じコマンドで製品を作り、動作を確かめられる。** これが Evv の目指す操作方法です。初回の環境構築を AI に任せた場合も、以降の作業は端末から繰り返せるようにします。

## コマンド体系

[単体版の導入手順](setup.md)に沿って `evv` を PATH に登録します。Go 版で現在使えるのは `evv --help`、`evv --version` と `evv sim list` です。以下の表は移行対象も含みます。ビルドや試験を含む一連の操作例は[従来版](python-cli.md)で実行できます。

Product のルートで、最初の引数に操作対象を指定します。別のディレクトリからは `evv product --root EvvBlink-RPI5 validate` や `evv sim --root EvvBlink-RPI5 list` のように対象を選べます。

| 操作 | 製品・実機 | 仮想環境 |
| --- | --- | --- |
| 構成の確認・環境の一覧 | `evv product validate` | `evv sim list` |
| ビルド | `evv product build` | `evv sim build` |
| 転送 | `evv product deploy` | — |
| 前面起動 | — | `evv sim run` |
| 起動 | `evv product start` | `evv sim start` |
| 状態確認 | `evv product status` | `evv sim status` |
| ログ表示 | `evv product logs` | `evv sim logs` |
| 試験 | `evv product test` | `evv sim test` |
| 停止 | `evv product stop` | `evv sim stop` |

**どちらの `build` も、その環境で実行するための成果物を揃えます。** `evv product build` は実機用の配布物を作ります。`evv sim build` はシミュレーターごとの処理を呼び出します。

- 実機のバイナリを使う場合は、配布物の照合や VM イメージの作成を行います。配布物がなければ、先に実機用ビルドが必要です。アプリの再コンパイルは行いません。
- ソースを共有する場合は、必要に応じてホスト用の実行ファイルや WASM を作ります。仮想デバイス自体のビルドが必要な製品もあります。

### Pi 5 版 Blink を試す

サブモジュールを取得済みの `EvvBlink-RPI5` に移動します。次は、ビルド環境と仮想 GPIO を使う権限を準備した ARM64 Linux / WSL での操作例です。Pi 5 版 Blink では、最初のビルドで実機用 ELF を作り、シミュレーション用の処理でその成果物を照合します。

```sh
evv product validate
evv product build
evv sim list
evv sim build
evv sim start
evv sim status
evv sim test
evv sim logs
evv sim stop
```

`evv sim test` は [Product の定義](https://github.com/ThousandsOfTies/EvvBlink-RPI5/blob/a3c171d2000666e7e00d4da4f398acbb08e63105/product.json) にある `evv.simulator.test` をたどり、`simulate.py test` を実行します。利用者は同じコマンドを使いながら、製品ごとに異なる入出力を試験できます。

シミュレーターの選択肢は `evv sim list` で確認できます。省略時は `local` です。Windows ARM64 で [OpenVMM（試験対応）](openvmm.md) を使うときは、`evv sim start --simulator openvmm` のように起動・確認・停止の各コマンドで指定します。Blink-RPI5 は単体で、StreamTx-RPI5 と StreamRx-Lyra はどちらの Product からでも 2 台をまとめて起動・停止します。

管理モードの `evv sim logs` は停止後も直近のログを各ファイルの末尾から最大 100 行（64 KiB 以内）表示します。`local` では Linux / WSL で起動時と同じユーザーを使います。`run` の出力は前面の端末で確認します。

### 実機操作の対応範囲

`deploy`、`start`、`status`、`logs`、`test`、`stop` は、各 Product が `product.json` の `evv.device` に定義した操作だけを呼び出します。未定義なら終了コード 2 で終了します。実機操作を仮想環境の処理に振り替えることはありません。

例として [EvvMyFriend-LyraZeroW](https://github.com/ThousandsOfTies/EvvMyFriend-LyraZeroW) は `"status": ["tools/device.py", "status"]` を定義しています。`evv product status` はこのスクリプト経由で実機の状態を取得します。この製品では転送、起動、状態確認、ログ表示、停止に対応しています。実機への転送や起動前に、各製品の README で接続先と前提条件を確認してください。

[EvvVibeRemote-M5StickC](https://github.com/ThousandsOfTies/EvvVibeRemote-M5StickC) では、`evv product test -- --port $SppCom --transport spp` で Plus2 の実機接続を試験できます。`$SppCom` はペアリング済みの発信ポートです。ボタン入力の確認には実機の操作が必要です。

### 既存のコマンドとの関係

従来の `evv product sim <操作>` と `evv product build --for simulation` は、互換性のためそれぞれ `evv sim <操作>` と `evv sim build` と同じ処理を呼び出します。`--simulator` はシミュレーターの選択、`--` 以降は対応する試験などへの引数に使います。

Product に依存しない `evv test -- <コマンド>` はローカルコマンドの実行用です。接続先の名前解決や設定の生成には [`evv services`](service-registry.md) を使います。

## 定型作業をコマンドに残すための設計方針

AI が不具合を調査する過程では、ログの読み方や試すべき条件をその場で判断します。同じ操作を次の担当者も行うと分かったら、**手順を実装し、その実装を通して作業を完了する**ところまでを AI の仕事とします。

| 見つかった課題 | 変更を置く場所 |
| --- | --- |
| ある製品で長押し中の動作を試験していなかった | Product の試験に操作と期待結果を追加し、既存の `evv sim test` で実行する |
| 複数の製品で同じ形式のログを毎回手作業で抽出している | 共通処理を Tools に置き、対象ログと判定条件は各 Product で選ぶ |
| ボードによって転送方法や起動条件が異なる | Board にボード固有の条件を記し、Tools の転送処理と Product の配布物を組み合わせる |
| 複数の製品で必要な操作を既存のコマンドで表せない | 共通 CLI に操作と引数を定義し、製品ごとの処理は Product から呼び出す |

コマンドの利用者が知りたいのは、対象、必要な入力、実行結果、失敗した箇所です。人が読めるメッセージと、AI や CI が判定できる終了コードを返します。テストでは期待値と観測値を、実機転送では対象機と成果物の版を記録できるようにします。

この分担で、新しい製品やボードを追加するたびに CLI 本体へ製品名の分岐を増やさずに済む構成を目指します。試験対応中の OpenVMM には、まだ本体側に Blink と Stream の製品別処理が残っています。

## 配布と初期設定

[Go 製の CLI](../cmd/evv/main.go) はユーザーごとに 1 つ配置します。[Plugin](../plugin.json) には AI が読む手順と導入用スクリプトを含めます。導入後に Plugin を削除しても、端末で同じ実行ファイルを使えます。配置先と確認方法は[導入手順](setup.md)にまとめています。

Product が必要とするツールは、選んだ操作に応じて準備します。たとえば Blink の `evv sim build` は `product.json` の `evv.simulation_build` から `build.py verify` を選びます。配線情報をアプリの設定に変換する処理は Product が持ちます。

### 将来の TODO

- [ ] OS・CPU 別のバイナリとチェックサムを GitHub Releases に公開し、インストーラーで取得・照合する。
- [ ] Plugin 経由での `/evv-setup`、更新、削除、別の AI ツールからの再導入を検証する。
- [ ] Product 固有のスクリプトと共有モジュールの依存解決方法を決める。
- [ ] 製品の検証・ビルド・実機操作、シミュレーター管理、名前解決、ローカル試験を Go 版に移行する。
- [ ] Pi 5 版 Blink でビルドから仮想環境での試験・停止までを従来版と比較する。

[前に戻る ― StickS3 のバイナリ透過シミュレーション](renode-sticks3.md) · [目次に戻る](../README.md#ドキュメントを読む順番)
