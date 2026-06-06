"""
Kindle Cloud Reader の DOM 構造を調査するデバッグスクリプト。
ブラウザを表示し、現在のページの DOM 要素・テキスト・iframe 情報を出力する。

使い方:
  python3 inspect_dom.py --url <book_url>
"""

import asyncio
import argparse
import json
from pathlib import Path

from playwright.async_api import async_playwright

SESSION_FILE = Path(__file__).parent / "session.json"

INSPECT_JS2 = """
() => {
    // Shadow DOM を再帰的に深掘りしてテキストが多い要素を探す
    const results = [];

    function walkDeep(root, depth, path) {
        if (depth > 20) return;
        const children = root.children || root.childNodes || [];
        for (const el of children) {
            if (!el.tagName) continue;
            const tag = el.tagName;
            const id = el.id || "";
            const cls = (el.className?.toString() || "").slice(0, 50);
            const text = (el.innerText || el.textContent || "").trim();
            const newPath = path + ">" + tag + (id ? "#" + id : "");

            if (text.length > 50) {
                results.push({ depth, path: newPath, tag, id, cls, textLen: text.length, sample: text.slice(0, 150) });
            }

            // Shadow DOM を持つ要素は中に入る
            if (el.shadowRoot) {
                walkDeep(el.shadowRoot, depth + 1, newPath + "::shadow");
            } else {
                walkDeep(el, depth + 1, newPath);
            }
        }
    }

    walkDeep(document.body, 0, "body");

    // テキスト量が多い順に上位20件（スクリプトは除外）
    const filtered = results.filter(r => r.tag !== "SCRIPT" && r.tag !== "STYLE" && r.tag !== "NOSCRIPT");
    filtered.sort((a, b) => b.textLen - a.textLen);
    return filtered.slice(0, 20);
}
"""

INSPECT_JS = """
() => {
    const result = {
        url: location.href,
        title: document.title,
        canvasCount: 0,
        shadowElements: [],
        deepElements: [],
        sampleText: ""
    };

    // canvas の数を確認（Canvas描画ならOCRが必要）
    result.canvasCount = document.querySelectorAll("canvas").length;

    // Shadow DOM を含む全要素を再帰探索
    const allElements = [];
    const walk = (root, depth, path) => {
        if (depth > 12) return;
        Array.from(root.children || []).forEach(el => {
            const tag = el.tagName;
            const id = el.id || "";
            const cls = (el.className?.toString() || "").slice(0, 60);
            const ownText = (el.innerText || el.textContent || "").trim();

            if (ownText.length > 30) {
                allElements.push({
                    depth, tag, id, cls,
                    textLen: ownText.length,
                    sample: ownText.slice(0, 120)
                });
            }

            // Shadow DOM があれば中も探索
            if (el.shadowRoot) {
                result.shadowElements.push({ tag, id, cls });
                walk(el.shadowRoot, depth + 1, path + " > shadow");
            } else {
                walk(el, depth + 1, path + " > " + tag);
            }
        });
    };
    walk(document.body, 0, "body");

    // テキスト量が多い順 上位20件
    allElements.sort((a, b) => b.textLen - a.textLen);
    result.deepElements = allElements.slice(0, 20);

    // body 全体のサンプルテキスト
    result.sampleText = (document.body.innerText || "").slice(0, 500);

    return result;
}
"""


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    args = parser.parse_args()

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            headless=False,
            channel="chrome",
            args=["--disable-blink-features=AutomationControlled"],
        )
        if SESSION_FILE.exists():
            state = json.loads(SESSION_FILE.read_text())
            context = await browser.new_context(
                storage_state=state,
                user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36",
            )
        else:
            context = await browser.new_context()

        page = await context.new_page()
        print(f"Opening: {args.url}")
        await page.goto(args.url)

        print("Waiting for reader to load (up to 40s)...")
        await asyncio.sleep(10)
        # "Learning reading speed" が消えるまで待つ
        for i in range(30):
            text = await page.evaluate("() => document.body.innerText || ''")
            if "Learning reading speed" not in text:
                print(f"  Reader ready after {10 + i}s")
                break
            await asyncio.sleep(1)
        await asyncio.sleep(3)  # 追加の安定待ち

        info = await page.evaluate(INSPECT_JS)
        print("\n=== DOM Inspection ===")
        print(json.dumps(info, ensure_ascii=False, indent=2))

        print("\n=== Shadow DOM Deep Scan ===")
        info2 = await page.evaluate(INSPECT_JS2)
        print(json.dumps(info2, ensure_ascii=False, indent=2))

        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
