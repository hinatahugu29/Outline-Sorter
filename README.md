# Outline Sorter

Blender 5.3+ のアウトライナーヘッダーに並べ替えボタンを追加する Extension（アドオン）です。  
オブジェクト名やコレクション構成を変更せず、Blender 5.3 のカスタムソート機能（`sort_index`）を使って直感的に並べ替えられます。

## 動作環境

- **Blender 5.3.0 以降**（5.3.1 で動作確認済み）

## 主な機能

アウトライナー上部ヘッダーの左端に **種類 / 名前 / 表示 / 頂点数** のボタンと **昇順・降順 / 詳細メニュー（`▼`）** を表示します。

- **1回目に押したボタン**：親ソート（**`1`・青ハイライト**）
- **2回目に押したボタン**：子ソート（**`2`・赤系ハイライト**）
  - 例：`種類` → `名前` の順に押すと「オブジェクト種類ごと → 同種類内は名前順」でソートされます
- **選択中のボタンをもう一度押す**：解除（親を外すと子が親に昇格、すべて外すと標準アルファベット順に戻ります）
- **`▼` メニュー**：現在のソート構成の確認、親・子それぞれの昇順／降順切り替え、コレクション並べ替え ON/OFF、選択クリア、`ソートなし（データ順）` への切替

## ファイル構成

```text
Outline-Sorter/
├── outline_sorter/
│   ├── blender_manifest.toml   # Extension マニフェスト
│   └── __init__.py             # アドオン本体
├── dist/
│   └── outline_sorter-0.2.1.zip  # インストール用 ZIP
└── README.md
```

## インストール手順

1. （旧バージョンを入れている場合）**編集 (Edit) > プリファレンス (Preferences) > アドオン (Add-ons)** から既存の `Outline Sorter` をアンインストールします。
2. 以下のいずれかの方法で `dist/outline_sorter-x.x.x.zip` をインストールします。
   - **メニューから**：**編集 > プリファレンス > エクステンションを取得（または アドオン）** の右上メニュー（`v`）から **ディスクからインストール...** を選択し、ZIP ファイルを指定
   - **ドラッグ＆ドロップ**：ZIP ファイルを Blender のウィンドウ上にそのままドラッグ＆ドロップ
3. インストール後、アウトライナー（`View Layer` または `Scenes` 表示）の上部ヘッダー左端にソートボタンが表示されます。

## ZIP のリビルド手順

コードを編集したあと、Blender 本体の公式コマンドを使って ZIP を再生成・検証できます。

### 1. バージョンを更新（必要な場合）

`outline_sorter/blender_manifest.toml` の `version` を更新します。

```toml
version = "0.2.2"
```

### 2. ビルド＆検証コマンド（PowerShell）

プロジェクトルート（`Outline-Sorter`）で実行します。

```powershell
# Blender のパス（Steam 版の例。環境に合わせて変更してください）
$BLENDER = "C:\Program Files (x86)\Steam\steamapps\common\Blender\blender.exe"

# ZIP を dist/ にビルド
& $BLENDER --command extension build --source-dir outline_sorter --output-dir dist --verbose

# 生成された ZIP の検証（ファイル名はバージョンに合わせて変更）
& $BLENDER --command extension validate dist\outline_sorter-0.2.1.zip
```

> `blender` に PATH が通っている場合は `& $BLENDER` の部分を `blender` に置き換えて実行できます。

### 3. 再インストール

新しく `dist/` に出力された ZIP ファイルを Blender へ上書きインストール（または旧版を削除してインストール）します。
