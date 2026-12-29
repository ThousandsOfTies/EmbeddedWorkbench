# Evv CLI の開発用ビルド

[Evv CLI のソースコード](../cmd/evv/)を変更し、手元で動作を確認する開発者向けの手順です。Evv を使って製品を開発する場合は、[Evv の導入手順](setup.md)を参照してください。

## 開発環境を用意する

[go.mod](../go.mod) に合わせて Go 1.22 以降を用意します。Product 作成のテストでは一時ディレクトリにリポジトリを作成するため、Git も必要です。

EmbeddedWorkbench リポジトリのルートで、作業する環境に応じて以下のコマンドを実行します。Windows と WSL ではそれぞれのシェルでビルドします。

## Windows（PowerShell）

```powershell
go test ./...
go build -trimpath -o dist/evv.exe ./cmd/evv
.\dist\evv.exe --version
.\dist\evv.exe --help
```

## Linux・WSL・macOS

```sh
go test ./...
go build -trimpath -o dist/evv ./cmd/evv
./dist/evv --version
./dist/evv --help
```

## ビルド結果を確認する

`go test` が成功し、`--version` に実行環境の OS と CPU が、`--help` にコマンド一覧が表示されることを確認します。たとえば ARM64 の Windows では `windows/arm64`、ARM64 の WSL では `linux/arm64` と表示されます。

`dist` 内の実行ファイルを直接呼び出すと、PATH に登録済みの Evv CLI を置き換えずに変更を試せます。確認した版を普段の開発にも使う場合は、[手動で導入する手順](setup.md#手動で導入する場合)に進みます。
