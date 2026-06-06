"""
Kindle Cloud Reader のネットワークリクエストを傍受して
本文データの取得経路を調べるスクリプト。

使い方:
  python3 intercept.py --url "https://read.amazon.co.jp/?asin=XXXXXXXXXX"
"""

import asyncio
import json
import argparse
import re
from pathlib import Path
from playwright.async_api import async_playwright

SESSION_FILE = Path(__file__).parent / "session.json"
OUTPUT_DIR = Path(__file__).parent / "intercept_log"


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument("--wait", type=int, default=40, help="待機秒数")
    args = parser.parse_args()

    OUTPUT_DIR.mkdir(exist_ok=True)
    responses_log = []

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            headless=False,
            channel="chrome",
            args=["--disable-blink-features=AutomationControlled"],
        )
        state = json.loads(SESSION_FILE.read_text()) if SESSION_FILE.exists() else None
        context = await browser.new_context(
            storage_state=state,
            user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36",
        )

        page = await context.new_page()

        # ネットワークレスポンスを傍受
        async def on_response(response):
            url = response.url
            ct = response.headers.get("content-type", "")
            # Amazonドメインのリクエストのみ記録
            if "amazon" not in url and "kindle" not in url:
                return
            try:
                body = await response.body()
                size = len(body)
            except Exception:
                size = -1
                body = b""

            entry = {
                "url": url[:120],
                "status": response.status,
                "content_type": ct,
                "size": size,
            }
            responses_log.append(entry)

            # 大きめのレスポンス（1KB以上）を保存
            if size > 1024:
                # URLからファイル名を生成
                fname = re.sub(r"[^\w\-.]", "_", url.split("?")[0][-50:])
                fpath = OUTPUT_DIR / f"{len(responses_log):04d}_{fname}"
                fpath.write_bytes(body)
                print(f"  [{response.status}] {size:7d}B  {ct[:40]:40s}  {url[:80]}")

        page.on("response", on_response)

        print(f"Opening: {args.url}")
        await page.goto(args.url)
        print(f"Waiting {args.wait}s for content to load...")
        await asyncio.sleep(args.wait)

        # サマリーを保存
        summary_path = OUTPUT_DIR / "summary.json"
        summary_path.write_text(json.dumps(responses_log, ensure_ascii=False, indent=2))
        print(f"\n合計 {len(responses_log)} リクエスト記録 → {OUTPUT_DIR}")

        # 種別ごとの集計
        by_type = {}
        for r in responses_log:
            ct = r["content_type"].split(";")[0].strip()
            by_type[ct] = by_type.get(ct, 0) + 1
        print("\nContent-Type 別件数:")
        for ct, n in sorted(by_type.items(), key=lambda x: -x[1]):
            print(f"  {n:4d}  {ct}")

        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
