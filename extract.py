"""
Kindle Cloud Reader テキスト抽出スクリプト

仕組み:
  1. Kindle Cloud Reader をブラウザで開く
  2. ネットワーク傍受で render tar（レイアウト情報）と PNG 画像を取得
  3. tar の layout.json から各単語の bounding box を読む
  4. PNG を単語ごとにクロップ → manga-ocr でテキスト化
  5. 全ページを結合して output.txt に書き出す

使い方:
  python3 extract.py --url "https://read.amazon.co.jp/?asin=XXXXXXXXXX" --output 書籍名.txt
  python3 extract.py --url "https://read.amazon.co.jp/?asin=XXXXXXXXXX" --output 書籍名.txt --headed  # ブラウザ表示
"""

import asyncio
import argparse
import hashlib
import io
import json
import tarfile
import sys
from pathlib import Path
from typing import Optional
from PIL import Image
from manga_ocr import MangaOcr
from playwright.async_api import async_playwright, Response

SESSION_FILE = Path(__file__).parent / "session.json"


# ─── ページ描画データを保持する構造 ───────────────────────────────────────────

class PageStore:
    def __init__(self):
        # page_index → { 'layout': [...], 'png': PIL.Image }
        self.pages = {}  # page_index -> { 'layout': [...], 'png': PIL.Image }
        self._lock = asyncio.Lock()

    async def add_layout(self, page_index: int, layout_nodes: list):
        async with self._lock:
            if page_index not in self.pages:
                self.pages[page_index] = {}
            self.pages[page_index]['layout'] = layout_nodes

    async def add_png(self, page_index: int, img: Image.Image):
        async with self._lock:
            if page_index not in self.pages:
                self.pages[page_index] = {}
            self.pages[page_index]['png'] = img

    async def is_ready(self, page_index: int) -> bool:
        async with self._lock:
            pd = self.pages.get(page_index, {})
            return 'layout' in pd and 'png' in pd

    async def get_page(self, page_index: int) -> Optional[dict]:
        async with self._lock:
            return self.pages.get(page_index)


# ─── layout.json からの単語座標抽出 ──────────────────────────────────────────

def extract_words_from_layout(layout, page_index, img_w, img_h):
    """layout.json の指定ページから単語 bbox リストを startPositionId 順で返す"""
    words = []

    def walk(node):
        if node.get('type') == 'word':
            x = node.get('x', 0)
            y = node.get('y', 0)
            w = node.get('width', 0)
            h = node.get('height', 0)
            x1 = max(0, int(x))
            y1 = max(0, int(y))
            x2 = min(img_w, int(x + w + 0.5))
            y2 = min(img_h, int(y + h + 0.5))
            if x2 > x1 + 2 and y2 > y1 + 2:
                words.append({
                    'box': (x1, y1, x2, y2),
                    'startId': node.get('startPositionId', 0),
                })
        for child in node.get('children', []):
            walk(child)

    for page_node in layout:
        if page_node.get('pageIndex') == page_index:
            walk(page_node)
            break

    words.sort(key=lambda w: w['startId'])
    return words


# ─── 1 ページ分のテキスト抽出 ─────────────────────────────────────────────────

def ocr_page(mocr, img, words):
    img_w, img_h = img.size
    texts = []
    for wd in words:
        x1, y1, x2, y2 = wd['box']
        crop = img.crop((x1, y1, x2, y2))
        cw, ch = crop.size
        # 小さすぎるクロップは拡大して精度を上げる
        if cw < 32 or ch < 32:
            scale = max(32 / max(cw, 1), 32 / max(ch, 1), 1.5)
            crop = crop.resize((int(cw * scale), int(ch * scale)), Image.LANCZOS)
        text = mocr(crop)
        texts.append(text)
    return ''.join(texts)


# ─── tar ファイル解析 ─────────────────────────────────────────────────────────

def parse_render_tar(data: bytes) -> tuple:
    """
    render tar を解析して (layout_data, [(page_index, png_bytes), ...]) を返す。
    layout.json の 'pageIndex' フィールドと page_data の順序から PNG との対応を推定。
    """
    layout = None
    page_data = None

    try:
        tf = tarfile.open(fileobj=io.BytesIO(data))
        names = tf.getnames()
        if 'layout.json' in names:
            layout = json.load(tf.extractfile('layout.json'))
        # page_data_X_Y.json から最小ページインデックスを取得
        for name in names:
            if name.startswith('page_data_'):
                pd_raw = json.load(tf.extractfile(name))
                page_data = pd_raw
                break
        tf.close()
    except Exception as e:
        print(f'  [tar parse error] {e}')

    return layout, page_data


# ─── メインの抽出ループ ───────────────────────────────────────────────────────

async def run_extraction(url: str, output_path: Path, max_pages: int, headed: bool):
    store = PageStore()
    # render tar と PNG を blob URL → page_index で紐付けるための一時ストレージ
    pending_tars = []  # (layout, page_data_list)
    png_queue = asyncio.Queue()

    print('[init] manga-ocr を読み込み中...')
    mocr = MangaOcr()
    print('[init] OCR 準備完了')

    async with async_playwright() as pw:
        launch_opts = dict(
            headless=not headed,
            channel='chrome',
            args=['--disable-blink-features=AutomationControlled'],
        )
        ctx_opts = dict(
            user_agent='Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36',
        )
        state = json.loads(SESSION_FILE.read_text()) if SESSION_FILE.exists() else None
        browser = await pw.chromium.launch(**launch_opts)
        context = await browser.new_context(storage_state=state, **ctx_opts)
        page = await context.new_page()

        # ── ネットワーク傍受 ──────────────────────────────────────────────────
        async def on_response(resp: Response):
            url_r = resp.url
            ct = resp.headers.get('content-type', '')
            try:
                if 'renderer/render' in url_r and 'x-tar' in ct:
                    data = await resp.body()
                    layout, pd_list = parse_render_tar(data)
                    if layout and pd_list:
                        pending_tars.append((layout, pd_list))
                        first_idx = pd_list[0]['pageIndex'] if pd_list else 0
                        print(f'  [tar] render tar 取得 (先頭ページ {first_idx}, layout {len(layout)} pages)')

                elif url_r.startswith('blob:') and 'image/png' in ct:
                    data = await resp.body()
                    img = Image.open(io.BytesIO(data)).convert('RGB')
                    await png_queue.put(img)
                    print(f'  [png] ページ PNG 取得 ({img.size})')
            except Exception as e:
                print(f'  [warn] response 処理エラー: {e}')

        page.on('response', on_response)

        # ── 書籍を開く ──────────────────────────────────────────────────────
        print(f'[open] {url}')
        await page.goto(url)
        print('[wait] リーダー読み込み待ち (20s)...')
        await asyncio.sleep(20)

        # ログイン確認
        if 'signin' in page.url or '/ap/' in page.url:
            print('[error] ログインページにリダイレクトされました。')
            print('  python3 login.py を実行して再ログインしてください。')
            await browser.close()
            return

        # ── ページ送りしながら全 PNG を収集 ──────────────────────────────────
        all_page_texts = []
        current_page = 0     # 受信した PNG の通し番号（0 始まり）
        consecutive_empty = 0
        prev_img_hash = None  # 末尾検出用：同一 PNG が続いたら終了
        png_buffer = []

        # tar 内の相対 page_index を PNG 受信順で割り当てるカウンタ
        # tar ごとに最初の pageIndex をオフセットとして記録
        tar_offsets = []  # [(global_start, layout), ...]  global_start = 最初の PNG 通し番号

        # 初回のレンダー待ち
        await asyncio.sleep(5)

        print(f'[extract] ページ抽出開始 (最大 {max_pages} ページ)')

        while current_page < max_pages:
            # キューに溜まった PNG を取り出す
            while not png_queue.empty():
                img = await png_queue.get()
                png_buffer.append(img)

                # 新しい tar が来ていたら offset を登録
                if pending_tars and (not tar_offsets or tar_offsets[-1][1] is not pending_tars[-1][0]):
                    tar_layout, tar_pd = pending_tars[-1]
                    tar_offsets.append((len(png_buffer) - 1 + current_page, tar_layout, tar_pd))

            if not png_buffer:
                consecutive_empty += 1
                if consecutive_empty >= 15:
                    print(f'[extract] ページ {current_page}: PNG が15秒取得できず終了')
                    break
                await asyncio.sleep(1)
                continue

            consecutive_empty = 0
            img = png_buffer.pop(0)
            img_w, img_h = img.size

            # 末尾検出：ページ送りしても同じ画像が返ってくる場合は終了
            img_hash = hashlib.md5(img.tobytes()).hexdigest()
            if img_hash == prev_img_hash:
                print(f'[extract] ページ {current_page}: 同一ページを検出 → 末尾と判断して終了')
                break
            prev_img_hash = img_hash

            # layout データを探す
            # tar_offsets の中で current_page に最も近い（かつ ≤ の）エントリを使用
            layout_for_page = None
            relative_idx = current_page
            for (g_start, tar_layout, tar_pd) in reversed(tar_offsets):
                if g_start <= current_page:
                    layout_for_page = tar_layout
                    relative_idx = current_page - g_start
                    break

            if layout_for_page is None and pending_tars:
                tar_layout, tar_pd = pending_tars[0]
                layout_for_page = tar_layout
                relative_idx = current_page

            if layout_for_page is not None:
                words = extract_words_from_layout(layout_for_page, relative_idx, img_w, img_h)
                if words:
                    text = ocr_page(mocr, img, words)
                    all_page_texts.append(text)
                    print(f'[extract] ページ {current_page} (rel={relative_idx}): {len(text)} 文字 (単語 {len(words)} 個)')
                else:
                    print(f'[extract] ページ {current_page}: layout なし → column 方式')
                    text = ocr_columns(mocr, img)
                    all_page_texts.append(text)
            else:
                print(f'[extract] ページ {current_page}: layout 未取得 → column 方式')
                text = ocr_columns(mocr, img)
                all_page_texts.append(text)

            # 途中保存（10ページごと）
            if current_page % 10 == 0:
                ckpt = output_path.with_suffix('.ckpt')
                ckpt.write_text('\n\n'.join(all_page_texts), encoding='utf-8')
                print(f'  [save] {current_page} ページ時点で途中保存 → {ckpt}')

            current_page += 1

            # 次ページへ（レンダリング完了を少し待つ）
            await page.keyboard.press('ArrowRight')
            await asyncio.sleep(2.5)

        await browser.close()

    # ── 出力 ──────────────────────────────────────────────────────────────────
    full_text = '\n\n'.join(all_page_texts)
    output_path.write_text(full_text, encoding='utf-8')
    # チェックポイントを削除（完了）
    ckpt = output_path.with_suffix('.ckpt')
    if ckpt.exists():
        ckpt.unlink()
    total_chars = len(full_text)
    print(f'\n[done] {current_page} ページ / {total_chars} 文字 → {output_path}')


def ocr_columns(mocr: MangaOcr, img: Image.Image) -> str:
    """layout が取得できないページ用の列ベース OCR（フォールバック）"""
    import numpy as np
    arr = np.array(img.convert('L'))
    col_density = (arr < 200).sum(axis=0)
    w, h = img.size
    threshold = 3
    in_text = False
    columns = []
    col_start = None
    for x in range(w):
        if col_density[x] > threshold:
            if not in_text:
                col_start = x
                in_text = True
        else:
            if in_text and (x - col_start) > 10:
                columns.append((col_start, x))
            in_text = False
    if in_text:
        columns.append((col_start, w))
    texts = []
    for x1, x2 in reversed(columns):
        col_img = img.crop((x1, 0, x2, h))
        texts.append(mocr(col_img))
    return ''.join(texts)


# ─── エントリーポイント ───────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description='Kindle Cloud Reader テキスト抽出')
    parser.add_argument('--url', required=True, help='書籍 URL (https://read.amazon.co.jp/?asin=XXXXXXXXXX)')
    parser.add_argument('--output', default='output.txt', help='出力ファイル名')
    parser.add_argument('--max-pages', type=int, default=500, help='最大ページ数 (default: 500)')
    parser.add_argument('--headed', action='store_true', help='ブラウザを表示して実行')
    args = parser.parse_args()

    if not SESSION_FILE.exists():
        print('[error] session.json が見つかりません。先に python3 login.py を実行してください。')
        sys.exit(1)

    asyncio.run(run_extraction(
        url=args.url,
        output_path=Path(args.output),
        max_pages=args.max_pages,
        headed=args.headed,
    ))


if __name__ == '__main__':
    main()
