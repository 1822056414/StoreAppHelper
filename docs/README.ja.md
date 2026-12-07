# StoreAppHelper

[简体中文](../README.md) · [English](README.en.md) · 日本語 · [Français](README.fr.md) · [Deutsch](README.de.md) · [Русский](README.ru.md)

StoreAppHelper は Windows 10 / 11 x64 向けのポータブルツールです。Microsoft Store でアプリを検索し、対応するパッケージをダウンロードできます。`.appx`、`.msix`、`.appxbundle`、`.msixbundle` のインストールと更新には Windows の機能を使います。

## 使い方

Windows x64 用 ZIP をダウンロードし、展開して `StoreAppHelper.exe` を実行します。ポータブル版には Python ランタイムが含まれています。ウィンドウ上部の「言語」メニューから、簡体字中国語、英語、日本語、フランス語、ドイツ語、ロシア語を選べます。変更はすぐに反映され、設定は次回起動時にも引き継がれます。[最新版](https://github.com/1822056414/StoreAppHelper/releases/latest)

1. **オンラインで探す。** オンラインのタブで、アプリ名、Microsoft Store の製品ページ URL、または 12 文字の Product ID を入力します。名前で検索した場合は、発行元を確認してから結果を選択し、ダウンロードリンクを取得します。
2. **パッケージを選ぶ。** バージョンとアーキテクチャを確認し、メインパッケージを選択します。ダウンロードのみ、またはダウンロードしてインストールを選べます。Retail は安定版のチャネルです。別のアーキテクチャのパッケージはダウンロードのみ可能です。
3. **手元のパッケージをインストールする。** メインパッケージを開き、バージョンと依存関係を確認します。同じフォルダーにある依存パッケージは自動で検出されます。ファイルやフォルダーを手動で追加することもできます。

インストールは Windows PowerShell の `Add-AppxPackage` で現在のユーザーに対して実行し、Windows がパッケージの署名を検証します。エラー `0x80073D02` が出た場合は、関連するアプリを終了して再試行するか、作業を保存してから強制終了オプションを有効にし、確認します。共有依存関係を使用中の別のアプリも終了する場合があります。

## オンラインサービスと互換性

- 名前検索では、入力した検索語を Microsoft Store の中国向け簡体字中国語カタログに送信します。アプリの名前と説明はストアの情報を表示します。一部の EXE/MSI 項目は公式ストアの製品ページで確認できます。有料、地域制限付き、または組織管理下のアプリは、利用権限や別のインストール方法が必要な場合があります。
- オンラインでパッケージを検索すると、選択した Product ID とチャネルが外部サービス [store.rg-adguard.net](https://store.rg-adguard.net/) に送信されます。パッケージ本体は Microsoft のダウンロード用ドメインから取得します。サービスがブラウザーでの確認を求めた場合は、確認後の結果ページを HTML として保存して読み込むか、Microsoft の HTTPS ダウンロードリンクを貼り付けます。
- ログは `%LOCALAPPDATA%\StoreAppHelper\Logs` に保存されます。インストールエラーを調べられるように、Windows の診断メッセージがそのまま記録されます。

## ソースコードから実行

Windows に Tkinter を含む Python 3.10 以降をインストールし、リポジトリのルートで次のコマンドを実行します。

```powershell
python source\app.py
python -m unittest discover -s source -v
```

Windows x64 用のポータブル版は、64 ビット版 Python 3.12 でビルドできます。

```powershell
py -3.12 -m pip install PyInstaller==6.22.3
py -3.12 build.py
```

ビルドすると `dist/StoreAppHelper.exe` が生成されます。

Copyright © 2026 1822056414. All rights reserved. [著作権表示](../COPYRIGHT.md)
