# Embedded Workbench

**コードを書いてビルドし、仮想の部品をつないで試し、実機に載せて確かめる。**\
Embedded Workbench は、そのための組み込み開発の作業台です。各段階で使う周辺機器や検証ツールは、別の製品や開発環境でも一つずつ使える形を目指します。

## ドキュメントを読む順番

1. この README で、Evv の概要と EvvBlink の実装例を読む。
2. [設計思想](docs/concept.md)で、Product Composition（製品構成）の考え方と App・Board・Tools・Product の分担を知る。
3. [開発環境の再開手順](docs/README.md)で、WSL の準備と現時点で動く範囲を確認する。
4. [移行記録](docs/gar-product-migration.md)で、製品構成と製品別の検証結果を読む。
5. [Linux SBC と MCU の仮想デバイス接続](docs/virtual-board-adapters.md)で、実行環境と WebPanel の間の構成を読む。
6. [疑似デバイスと仮想コントローラの通信仕様案](docs/virtual-device-protocol.md)で、TCP 上の JSON とバスごとの動作を読む。
7. [接続先を名前で指定する](docs/service-registry.md)で、共通の名前辞書と各環境への渡し方を読む。

## 何をする作業台か

![編集先とビルド先はそれぞれ Localhost、Remotehost、Codespaces から選ぶ。SBC 向けは VirtualBox、AWS VM、WSL 2。MCU 向けは Renode、Wokwi、Node.js + WASM。MCU の実機候補は ESP32、STM32、RP2040、RP2350、Nordic nRF52840。](assets/development-paths.svg)

**バイナリ透過性**。CPU アーキテクチャと ABI が互換で、必要なライブラリが揃えば、Linux の仮想環境と実機で同じバイナリを使えます。

## 実装例 ― 同じLチカアプリを３つのボードへ

App・Board・Tools に製品固有の配線やコード、ビルド・試験の手順を組み合わせて製品を定義することを、[Product Composition（製品構成）](docs/concept.md#product-composition-で製品を定義する)と呼びます。この例では、LED を点滅させ、ボタンで点滅の速さを切り替える同じアプリを３つのボードで使います。

各 Product の `main` では、共通アプリ `evv-app-blink` の同じコミットを `repos/app/` に、使用するボードリポジトリを `repos/board/` に取り込みます。`product.json` がこの組み合わせを指定し、`hardware/connections.csv` がボタンと LED の配線を定義します。 [共通 App](https://github.com/ThousandsOfTies/evv-app-blink)

App は標準 C++ で点滅の動作と点滅間隔のログを定義します。各 Product の `src/main.cpp` が、配線 CSV から生成されたピン設定を使って、実行環境ごとに App と Board の I/O をつなぎます。

| ボード | Product と実行手順 |
| --- | --- |
| ESP32 DevKit | [EvvBlink-ESP32DevKit](https://github.com/ThousandsOfTies/EvvBlink-ESP32DevKit) |
| RP2350-PLUS | [EvvBlink-RP2350Plus](https://github.com/ThousandsOfTies/EvvBlink-RP2350Plus) |
| Luckfox Lyra Plus | [EvvBlink-LyraPlus](https://github.com/ThousandsOfTies/EvvBlink-LyraPlus) |

Product のルートでは、`evv product validate` で配線やコンポーネントを確認し、`evv product build` で対象ボード向けの成果物を作れます。GAR から移行した Product は、固定されたアプリ・ボード・ツールと既存のビルド処理を使います。仮想環境用のビルドを定義している場合は `evv product build --for simulation` を使います。`evv test` はローカルのテストコマンドを実行します。

ローカルシミュレーターを持つ Product は、Linux / WSL で `evv product sim start`、`status`、`test`、`stop` を使えます。前面で起動する場合は `evv product sim run` を使います。製品ごとの準備と試験範囲は [GAR から Evv Product への移行](docs/gar-product-migration.md) にまとめています。

### AI にセットアップを頼む

GitHub での配布後は、Windows の端末から `gh skill` でスキルを直接入れられます。事前のクローンは不要です。

| エージェント | 端末でスキルを入れる | チャットで呼び出す |
| --- | --- | --- |
| Codex | `gh skill install ThousandsOfTies/EmbeddedWorkbench evv-install --agent codex --scope user` | `$evv-install` |
| GitHub Copilot | `gh skill install ThousandsOfTies/EmbeddedWorkbench evv-install --agent github-copilot --scope user` | `/evv-install` |
| Claude Code | `gh skill install ThousandsOfTies/EmbeddedWorkbench evv-install --agent claude-code --scope user` | `/evv-install` |

スキルを呼び出すと、必要に応じて Embedded Workbench 本体を取得し、Python 3.11 以降の環境に `evv` をセットアップします。確認に成功すると `evv ready` が出ます。

セットアップ後は、同じ Agent に「Embedded Workbench で新しい Product リポジトリを作って」と頼めます。インストール済みのスキルに、アプリ・ボード・ツールの推奨配置と配線定義の作り方が含まれます。

配布前に手元のリポジトリで試す場合は、リポジトリのルートで `ThousandsOfTies/EmbeddedWorkbench` を `.` に置き換え、`--from-local` を付けます。

### 手動で試す

Python 3.11 以降の仮想環境で実行します。

```console
python -m pip install -e .
evv test -- python -c "print('Hello from evv')"
```
