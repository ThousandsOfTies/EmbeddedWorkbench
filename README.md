# Embedded Workbench

Embedded Workbench（Evv）は、組み込み製品の開発から出荷後の不具合調査までを支える作業台です。

## Evv が提供する 4 つの機能

1. **コーディング支援**　App・Board・Tools と Product 固有のコードや配線の置き場所を決め、どこを変更すればよいか分かるようにします。
2. **シミュレーション**　実機に配布するバイナリをそのまま動かし、仮想の部品で入出力を確認します。Linux SBC では互換性のある ARM64 環境で、StickS3 ではパッチを適用した Renode と Evv のボードモデルで実証しました。
3. **実機検証と不具合修正**　成果物を実機へ転送し、起動、動作確認、ログ採取、原因調査、修正、再試験を繰り返します。現在の実機操作は製品ごとに対応範囲が異なります。
4. **人と AI が共通で使うコマンド**　上の 3 つの作業で繰り返す手順をコマンドとして定義します。AI が手順を改善したら、コマンドの実装に反映して実行し、人も同じ操作で結果を確かめられるようにします。

MCU のシミュレーションを設計するときは、[Renode にボードがないときの優先順位](docs/concept.md#renode-にボードがないときの優先順位)を参照してください。

## Product で使うコマンド

新しい製品のひな形は、作業用の親ディレクトリで [`evv product create`](docs/cli-and-setup.md#product-を新規作成する) を実行して作ります。

```sh
evv product create EvvDemo-RPI5
```

既存の Product では、そのルートで `evv product` と `evv sim` を使います。たとえば `evv sim list` で製品に定義されたシミュレーターを確認できます。

[Go 単体版](docs/setup.md) では Product の新規作成とシミュレーターの一覧表示ができます。ビルドや試験は[従来版](docs/python-cli.md)で実行できます。

[コマンド一覧と実行例](docs/cli-and-setup.md)で、実機向けの `evv product build` とシミュレーション向けの `evv sim build` の使い分けを確認できます。

## ドキュメントを読む順番

1. [何をする作業台か](docs/overview.md)で、製品の開発から実機検証までの流れと、仮想環境で確認できる範囲をつかむ。
2. [Evv Product の実装例](docs/product-example.md)で、EvvBlink を題材に、3 つのボードで共通化する処理と製品ごとに変える配線や起動処理を見る。
3. [Evv の導入手順](docs/setup.md)で、`gh skill install` を使って AI に導入を依頼する方法と、手動で CLI を導入する方法を確認する。
4. [設計思想](docs/concept.md)で、Product Composition（製品構成）と、人と AI が定型作業をコマンドに残す理由を知る。
5. [開発環境の再開手順](docs/README.md)で、Snapdragon 機の WSL 環境と試験結果を確認する。
6. [移行記録](docs/gar-product-migration.md)で、製品構成と製品別の検証結果を読む。
7. [Evv Bridge の TCP 接続](docs/evv-bridge.md)で Koyori の実装と検証範囲を確認し、[Linux SBC と MCU の仮想デバイス接続](docs/virtual-board-adapters.md)でバスごとの共通化案を読む。
8. [疑似デバイスと仮想コントローラの通信仕様案](docs/virtual-device-protocol.md)で、TCP 上の JSON とバスごとの動作を読む。
9. [接続先を名前で指定する](docs/service-registry.md)で、共通の名前辞書と各環境への渡し方を読む。
10. [OpenVMM で Linux SBC を動かす](docs/openvmm.md)で、Blink の単体試験と Stream の 2 台の VM を使う結合試験を試す。
11. [StickS3 のバイナリ透過シミュレーション](docs/renode-sticks3.md)で、VibeRemote の実機用 BIN を Renode で起動し、WebPanel から操作した結果と必要なパッチを確認する。
12. [共通コマンドと配布構想](docs/cli-and-setup.md)で、製品やシミュレーターの操作方法と、CLI とスキルの役割分担を確認する。

## Evv 自体を開発する方へ

[Evv CLI の開発用ビルド](docs/cli-development.md)に、Go でのテスト、ビルド、動作確認の手順をまとめています。
