# 接続先を名前で指定する

> ここで紹介する `evv services` は[従来版](python-cli.md)で実行できます。Go 単体版への移行は今後の予定です。

**接続先の正本は、実行環境ごとに一つの `services.json` とする。** 仮想 LCD に渡すのは `sticks3.display-spi`、WebPanel の LCD 部品に渡すのは `display`。IP アドレスとポートを変えるときは辞書を差し替える。組み込み向けに生成した定数も同じ辞書に由来する。

この文書は名前辞書の設計案です。以下の CLI と Python の例は試作版のインターフェースを示します。GitHub の `main` には設計を掲載しています。

| 参照時点 | 参照する側 | 辞書を変更したとき |
| --- | --- | --- |
| ビルド時 | C/C++ の生成ヘッダーを使うプログラム | 再生成し、再ビルドして配布する |
| 起動時 | 仮想コントローラ、GPIO Bridge、シミュレータ | 新しい起動時に読み込む |
| 利用時 | CLI や接続の都度 `Services.load()` を呼ぶプログラム | 次の名前解決に反映する |
| パネルの配布時・起動時 | WebPanel が読み込む ES モジュール | 再生成して再読み込みする。セッションをまたいでキャッシュしない |

## 辞書と名前の付け方

```json
{
  "sticks3.display-spi": "tcp://127.0.0.1:5300",
  "buttons": "ws://127.0.0.1:8100/gpio",
  "display": "ws://127.0.0.1:8300/lcd",
  "panel.health": "http://127.0.0.1:8080/health"
}
```

- UTF-8 の JSON オブジェクトに、名前と URI を一対一の項目として書く。名前は小文字英字で始め、英小文字と数字のまとまりを `.` と `-` で区切れる。空の辞書、重複キー、未登録名、指定方式との不一致はエラー。固定ポートを代用しない。
- バスは `<ボードの識別名>.<用途>`、公開する部品の接続先は `display` などの役割名とする。ボードの違いは配線側から渡す名前で表す。同じ仮想 IC に別のボードの名前を渡せる。I²C アドレスや GPIO の線番号は配線情報に残す。
- `tcp` はホスト名とポートを必須とし、パスを持たない。`http`、`https`、`ws`、`wss` はパスを持てる。資格情報、クエリ、フラグメントは含めない。例はすべて同じマシン上で試すための値であり、起動中のサービス一覧ではない。
- TCP の URI はクライアント側、WebSocket の URI はブラウザ側から到達できるものを指定する。別の PC でパネルを開く場合、ブラウザのループバックはその PC を指す。HTTPS で配信する場合は `wss` を使う。

## 試作版の CLI 使用例

試作版を使う場合は、上の JSON を `services.json` として保存し、そのディレクトリで実行する。

```sh
evv services --file services.json resolve sticks3.display-spi --scheme tcp
evv services --file services.json export --format header --output services.h sticks3.display-spi
evv services --file services.json export --format web --output services.mjs display buttons
```

`--file` を省略すると環境変数 `EVV_SERVICES` を読む。指定がない、読み込めない、または解決できないときは終了コード 2。生成先の親ディレクトリは事前に作る。生成失敗時はビルドまたは起動を中止し、前回の生成物を使い続けない。

### 小規模な C/C++ 環境

ビルド手順で上の `export --format header` を実行し、辞書と選択名を生成の依存関係に含める。ターゲットで JSON パーサーや名前解決用デーモンを動かす必要はない。

```c
#include "services.h"
const char display_bus[] = EVV_SERVICE_STICKS3_DISPLAY_SPI;
```

名前は大文字に変換し `.` と `-` を `_` に置き換える。選択した名前同士が同じマクロに変換される場合は生成を拒否する。実行時にポートを決めるサービスには、起動時か利用時の参照を選ぶ。MCU エミュレーションでは通常、名前を解決するのは開発 PC 側で、実機用ファームウェアにはこのヘッダーも TCP 処理も不要。

### 仮想コントローラ

```python
import socket
from urllib.parse import urlsplit
from embedded_workbench.services import Services

def connect_bus(services, bus_name):
    endpoint = urlsplit(services.resolve(bus_name, "tcp"))
    return socket.create_connection((endpoint.hostname, endpoint.port), timeout=2)
```

起動時に `services = Services.load()` を一度実行し、`connect_bus(services, bus_name)` に渡す。利用時に参照する場合は接続開始ごとに `Services.load()` を呼ぶ。進行中のバス転送を別の接続先へ自動的に引き継がない。

### WebPanel

HTTP でパネルと生成モジュールを配信する。WebPanel 側の接続処理が部品の `src` から公開名を読み、各データソースへ接続する。次は組み込み例。

```html
<evv-lcd src="display"></evv-lcd>
<script type="module">
  import { resolveService } from "./services.mjs";
  const lcd = document.querySelector("evv-lcd");
  const socket = new WebSocket(resolveService(lcd.getAttribute("src")));
</script>
```

`web` 出力は明示した `ws` / `wss` の項目だけを含む。内部バスやヘルスチェックを含む辞書全体は配信ディレクトリに置かない。

## Product からの起動

`product.json` の `evv.simulator` 設定例。`run` のスクリプトは Product 側で用意する。

```json
{
  "run": "simulate.py",
  "services": "simulation/services.json",
  "health_service": "panel.health"
}
```

`evv sim` は `services` または `health_service` があれば名前解決を使う。セッション用の `EVV_SERVICES` が優先し、未設定なら Product ルートからの相対パス `services` を使う。選択した辞書を検査し、絶対パスを `EVV_SERVICES` として子プロセスに渡す。各フックもこの辞書から名前を引く。スクリプト内の数値や任意のコマンド引数を自動的に書き換える機能はない。

`health_service` は任意。管理コマンドの監視先には従来どおり `http://127.0.0.1:<port>` と任意のパスを使う。名前解決を使う設定に `health_url` は併記できない。辞書を失っても組み込みの `sim stop` はローカルの管理ソケットで停止できる。両方の新設定がない従来の Product は従来どおり動作する。

## セッションごとにポートを割り当てる場合

1. 起動側が実行専用の非公開ディレクトリを作る。アダプタなどの提供側が空きポートで待ち受け、確定した接続先を起動側へ返す。
2. 起動側だけが全項目を集め、`Services(entries).publish(path)` で同じディレクトリ内の一時ファイルから一括置換する。複数プロセスによる部分更新は行わない。
3. 起動側が `EVV_SERVICES` を指定して利用側を開始し、パネル用ファイルもその辞書から生成する。接続側は自分の名前を解決できなければ起動を中止する。

`publish` は辞書の書き出しを担当する。待受ポートの取得や収集は呼び出し側の責務。`evv sim start` で監視先を名前解決する場合はコマンド実行前に辞書を用意する。現行の管理コマンドは Product ルート単位で一つのプロセスを管理する。

[前に戻る ― 疑似デバイスと仮想コントローラの通信仕様案](virtual-device-protocol.md) · [目次に戻る](../README.md#ドキュメントを読む順番) · [次へ進む ― OpenVMM で Linux SBC を動かす](openvmm.md)
