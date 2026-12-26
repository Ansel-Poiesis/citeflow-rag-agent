"""Optional Edge regression. Run python tests/check_eval_switch.py with Playwright installed."""

from pathlib import Path
from urllib.parse import parse_qs, urlsplit


WEB = Path(__file__).resolve().parents[1] / "citeflow" / "web"


def check(page):
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    mode = "ok"

    def local(route):
        url = urlsplit(route.request.url)
        if url.netloc != "localhost" or route.request.method != "GET":
            return route.abort()
        if url.path == "/":
            return route.fulfill(path=WEB / "index.html", content_type="text/html")
        if url.path.startswith("/assets/"):
            path = (WEB / url.path[len("/assets/"):]).resolve()
            if path.is_relative_to(WEB) and path.suffix in (".js", ".css"):
                mime = "application/javascript" if path.suffix == ".js" else "text/css"
                return route.fulfill(path=path, content_type=mime)
        if url.path != "/api/eval-report":
            return route.fulfill(json={})
        dataset = parse_qs(url.query)["dataset"][0]
        if mode == "503":
            return route.fulfill(status=503, json={"detail": "暂不可用"})
        if mode == "invalid":
            return route.fulfill(body="{", content_type="application/json")
        count = 57 if dataset == "main" else 20
        report = {"run_id": dataset, "case_count": count, "variants": {
            "demo": {"label": "test", "buckets": {dataset: {"passed": 1, "total": count, "rate": 1 / count}}}
        }}
        route.fulfill(json={"dataset": dataset, "available": True, "report": report})

    page.route("**/*", local)
    # Hold exactly one body after its HTTP response arrived. No timed sleeps.
    page.add_init_script("""{
      const request = window.fetch.bind(window);
      window.fetch = async (url, options) => {
        const result = await request(url, options);
        if (window.hold && url.startsWith('/api/eval-report')) {
          window.hold = false;
          const read = result.json.bind(result);
          result.json = async () => {
            const data = await read();
            await new Promise(resolve => window.release = resolve);
            return data;
          };
        }
        return result;
      };
    }""")
    page.goto("http://localhost/")
    page.click('[data-view="eval"]')
    page.wait_for_selector("#evalBucketTbody tr")

    def empty():
        for selector in ["#evalKpis", "#evalMainThead", "#evalMainTbody", "#evalBucketThead", "#evalBucketTbody"]:
            assert not page.text_content(selector).strip(), selector

    assert "57 题" in page.inner_text("#evalKpis")
    mode = "503"
    page.click('[data-ds="holdout"]')
    page.wait_for_function("document.querySelector('#evalMeta').textContent.includes('503')")
    empty()
    mode = "invalid"
    page.click('[data-ds="holdout"]')
    page.wait_for_function("document.querySelector('#evalMeta').textContent.includes('未能读取')")
    empty()
    mode = "ok"
    page.evaluate("window.hold = true")
    page.click('[data-ds="main"]')
    page.wait_for_function("typeof window.release === 'function'")
    empty()
    page.click('[data-ds="holdout"]')
    page.wait_for_selector("#evalBucketTbody tr")
    page.evaluate("() => {window.release(); return new Promise(requestAnimationFrame)}")
    assert "20 题" in page.inner_text("#evalKpis")
    assert "holdout" in page.inner_text("#evalBucketTbody")
    assert not errors, errors


if __name__ == "__main__":
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge")
        check(browser.new_page(service_workers="block"))
        browser.close()
        print("评测切换通过，含 503、损坏的 JSON、加载时清空与迟到的旧响应。")
