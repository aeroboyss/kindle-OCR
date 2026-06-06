# Kindle Cloud Reader テキスト抽出ツール

Kindle Cloud Reader (read.amazon.co.jp) の書籍テキストを抽出します。

## 仕組み

```
Playwright でページ自動送り
  → ネットワーク傍受で render tar（レイアウト情報）と PNG を取得
  → tar の layout.json から各単語の正確な座標を読む
  → PNG を単語ごとにクロップ → manga-ocr（日本語特化）
  → 全ページ結合 → output.txt
```

## セットアップ（初回のみ）

```bash
pip3 install playwright manga-ocr pillow numpy
python3 -m playwright install chromium
```

## 使い方

### Step 1: ログイン（初回・セッション切れ時）

```bash
python3 login.py
```

Chrome が開くのでAmazon アカウントでログイン。Kindle ライブラリが表示されると自動保存。

### Step 2: テキスト抽出

```bash
python3 extract.py \
  --url "https://read.amazon.co.jp/?asin=XXXXXXXXXX" \
  --output 書籍名.txt
```

`XXXXXXXXXX` は書籍の ASIN（Amazonの商品ページやライブラリ URL から確認）。

**オプション:**
| オプション | デフォルト | 説明 |
|---|---|---|
| `--max-pages` | 500 | 最大ページ数 |
| `--headed` | off | ブラウザを表示して実行（デバッグ用）|

### 別の書籍を抽出する

**Step 1: ASIN を確認する**

以下のいずれかの方法で確認できます。

① **Kindle Cloud Reader のライブラリから**
https://read.amazon.co.jp を開き、書籍のサムネイルにマウスを乗せると
ブラウザ下部に `https://read.amazon.co.jp/?asin=XXXXXXXXXX` が表示される。

② **Amazon の商品ページから**
商品ページの URL に含まれる `/dp/XXXXXXXXXX` の英数字10文字が ASIN。

**Step 2: 抽出を実行する**

```bash
python3 extract.py \
  --url "https://read.amazon.co.jp/?asin=XXXXXXXXXX" \
  --output 書籍タイトル.txt
```

**例（複数冊まとめて処理したい場合）:**

```bash
# 書籍A
python3 extract.py --url "https://read.amazon.co.jp/?asin=B0XXXXXXXX" --output bookA.txt

# 書籍B
python3 extract.py --url "https://read.amazon.co.jp/?asin=B0YYYYYYYY" --output bookB.txt
```

ログインセッションは `session.json` に保存されているため、2冊目以降はログイン不要です。

**ページ数が多い場合（300ページ超）:**

```bash
python3 extract.py \
  --url "https://read.amazon.co.jp/?asin=XXXXXXXXXX" \
  --output 書籍名.txt \
  --max-pages 1000
```

## 注意事項

- `session.json` にログイン情報が保存されます。共有・バックアップしないでください。
- セッションは数週間〜数ヶ月有効。切れたら `python3 login.py` で再ログイン。
- manga-ocr モデルは初回実行時に自動ダウンロード（約400MB）。
- テキスト書籍（小説・ビジネス書）向けです。マンガ・雑誌（画像主体）は精度が下がります。
- 軽微な誤字（例：`ＡＩ` → `Ａ！`）が発生することがあります。

## ファイル構成

```
kindle_extractor/
├── extract.py       # メインスクリプト ★
├── login.py         # ログイン用 ★
├── session.json     # セッション保存（自動生成）
├── inspect_dom.py   # デバッグ用
├── intercept.py     # デバッグ用
└── README.md
```
