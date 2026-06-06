"""
Kindle Cloud Reader にログインしてセッションを保存するスクリプト。

ブラウザが開いたら Amazon アカウントでログインしてください。
Kindle ライブラリ画面が表示されると自動でセッションが保存されます。

使い方:
  python3 login.py
"""

import asyncio
import json
from pathlib import Path
from playwright.async_api import async_playwright

SESSION_FILE = Path(__file__).parent / "session.json"
TARGET_URL = "https://read.amazon.co.jp"


async def main():
    print("ブラウザを起動します...")
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            headless=False,
            channel="chrome",
            args=["--disable-blink-features=AutomationControlled"],
        )
        context = await browser.new_context(
            user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36",
        )
        page = await context.new_page()
        await page.goto(TARGET_URL)

        print("=" * 50)
        print("ブラウザが開きました。")
        print("Amazon アカウントでログインしてください。")
        print("Kindle ライブラリ画面（本棚）が表示されると自動で保存されます。")
        print("（最大5分待機）")
        print("=" * 50)

        # 最初の60秒はリダイレクト待ち・ログイン操作のため無視
        await asyncio.sleep(60)

        # ログイン完了を最大5分待つ（認証Cookieの存在も確認）
        for i in range(300):
            await asyncio.sleep(1)
            try:
                url = page.url
            except Exception:
                break
            if "read.amazon.co.jp" in url and "signin" not in url and "/ap/" not in url:
                # 認証Cookieが揃っているか確認
                cookies = await context.cookies()
                auth_cookies = [c for c in cookies if c["name"] in ("at-acbjp", "session-token", "x-main")]
                if not auth_cookies:
                    # まだ認証完了していない
                    continue
                print(f"\nログイン確認: {url}")
                print("  ページ読み込み完了を待っています...")
                try:
                    await page.wait_for_load_state("networkidle", timeout=15000)
                except Exception:
                    pass
                await asyncio.sleep(3)
                storage = await context.storage_state()
                n = len(storage.get("cookies", []))
                print(f"  取得Cookie数: {n}")
                SESSION_FILE.write_text(json.dumps(storage, ensure_ascii=False, indent=2))
                print(f"セッション保存完了: {SESSION_FILE}")
                await browser.close()
                return
            if i % 20 == 19:
                print(f"  待機中... {i + 11}秒経過（ログインしてください）")

        print("タイムアウト（5分）: ログインを検知できませんでした。再実行してください。")
        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
