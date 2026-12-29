# Evv の導入手順

**Evv の本体は Go で作った実行ファイル 1 個です。** 保存先のディレクトリを PATH に追加すると、どの Product からでも `evv` と入力して実行できます。

## Evv の構成

| 構成要素 | 役割 |
| --- | --- |
| [Evv CLI](../cmd/evv/main.go) | 人と AI が共通で使用するコマンドです。Product の定義に従って、ビルド、シミュレーション、実機操作などを実行します。 |
| [`evv-setup`](../skills/evv-setup/SKILL.md) | Evv CLI のインストール・更新と動作確認を AI に依頼するためのスキルです。OS ごとのインストールスクリプトを含みます。 |
| [Product](product-example.md) | アプリ、ボード、配線、製品固有の処理やツールを定義します。SDK やシミュレーターは製品ごとに必要な段階で準備します。 |

**Go 単体版（プレビュー）** では、`evv product create` で新しい Product を作成し、`evv sim list` で製品に定義されたシミュレーターを確認できます。製品の検証・ビルド、シミュレーターの起動、実機操作には[従来の Python 版](python-cli.md)を使ってください。

## 導入する

Windows では PowerShell を開き、WSL では使いたいディストリビューションにログインします。**両方で Evv を使う場合は、それぞれの環境で導入します。**

| 実行環境 | スキルの保存先 | CLI の保存先 |
| --- | --- | --- |
| Windows | `%USERPROFILE%\.agents\skills\` | `%LOCALAPPDATA%\Programs\Evv\evv.exe` |
| WSL・Linux・macOS | `~/.agents/skills/` | `~/.local/bin/evv` |

### AI に依頼する場合

`evv-setup` が実行環境の OS と CPU を判定し、対応する Evv CLI をインストールします。

> **プレビュー版の制限**　[GitHub Releases](https://github.com/ThousandsOfTies/EmbeddedWorkbench/releases) からの自動取得は[今後の対応予定](cli-and-setup.md#将来の-todo)です。現在は手元にある Evv CLI の実行ファイルを使います。

#### 1. スキルをインストールする

[`gh skill install`](https://cli.github.com/manual/gh_skill_install) が使える GitHub CLI を用意します。次のコマンドは Windows（PowerShell）・WSL・Linux・macOS で共通です。`--dir` でユーザーのホームにある `~/.agents/skills/` を指定すると、この場所に対応するエージェントでスキルを共有できます。Product ごとのインストールは不要です。

```sh
gh skill install ThousandsOfTies/EmbeddedWorkbench evv-setup --dir "$HOME/.agents/skills"
```

手元の EmbeddedWorkbench から導入する場合は、リポジトリのルートで `gh skill install . evv-setup --from-local --dir "$HOME/.agents/skills"` を実行します。

#### 2. AI に CLI のインストールを依頼する

スキルを導入した環境で AI を開き、次のように依頼します。プレビュー版では、実行ファイルの場所も伝えてください。

> `evv-setup` スキルを使って Evv CLI をインストールし、`evv --version` と `evv --help` で動作を確認してください。

### 手動で導入する場合

スキルのインストールは不要です。EmbeddedWorkbench のルートで付属スクリプトを直接実行します。バイナリのパスは手元の配置に合わせてください。

**Windows（PowerShell）**

```powershell
.\skills\evv-setup\scripts\install.ps1 -BinaryPath .\dist\evv.exe
Get-Command evv
evv --version
evv --help
```

インストーラーはユーザーの PATH に Evv のディレクトリを一度だけ追加します。ほかの端末では開き直しが必要な場合があります。更新時は新しいバイナリを指定して同じ手順を繰り返します。

**Linux・WSL・macOS**

```sh
sh skills/evv-setup/scripts/install.sh ./dist/evv
export PATH="$HOME/.local/bin:$PATH"
evv --version
evv --help
```

必要なら `export` の行をシェルの設定ファイルに追加します。WSL 内で使うときは Linux 版を用意します。

## Product で使う

新しい製品を作るときは、Git を用意し、作業用の親ディレクトリで次のコマンドを実行します。人も AI も同じコマンドを使います。

```sh
evv product create EvvDemo-RPI5
```

新しいディレクトリに Git リポジトリと製品構成のひな形が作られます。部品の指定方法は [Product を新規作成する](cli-and-setup.md#product-を新規作成する) を参照してください。

Product のルートで `evv sim list` を実行すると、`product.json` に定義されたシミュレーターが表示されます。次の例では、EmbeddedWorkbench と同じ親ディレクトリにある EvvBlink-RPI5 を使います。

```sh
cd ../EvvBlink-RPI5
evv sim list
```

EvvBlink-RPI5 では `local` と `openvmm` が表示されます。各環境での操作は[コマンド一覧と実行例](cli-and-setup.md#コマンド体系)を、製品ごとの配線やビルド手順の管理方法は[設計思想](concept.md#evvblink-に見る責務の分け方)を参照してください。

[前に戻る ― Evv Product の実装例](product-example.md) · [目次に戻る](../README.md#ドキュメントを読む順番) · [次へ進む ― 設計思想](concept.md)
