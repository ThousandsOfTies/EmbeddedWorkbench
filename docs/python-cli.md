# 移行中の操作を従来版で実行する

ビルド、実機操作、シミュレーターの起動、`evv services` など、[Go 単体版](setup.md)に未移行の操作を試すための手順です。Python 3.11 以降を使用します。既に準備済みの環境があれば、そのまま使えます。

EmbeddedWorkbench のルートで初回のみ次を実行します。

**Windows（PowerShell）**

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\evv.exe --help
```

**Linux・WSL**

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/evv --help
```

Windows と Linux ではそれぞれの環境に対応した作業ディレクトリを使ってください。

## コマンドの使い分け

[操作例](cli-and-setup.md)の `evv` には、上で用意した従来版の絶対パスを指定できます。端末内で一時的に従来版を優先する場合は、EmbeddedWorkbench のルートで PowerShell なら `.\.venv\Scripts\Activate.ps1`、Linux なら `. .venv/bin/activate` を実行し、対象の Product に移動します。

```sh
cd ../EvvBlink-RPI5
evv product validate
evv sim list
```

仮想環境を有効にした場合は `deactivate` で終了します。単体版に戻ったことは `evv --version` で確認できます。
