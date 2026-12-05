"""Capture the README screenshots of Cartly Support, in light and dark mode.

    uv run python scripts/screenshots.py [--app http://127.0.0.1:8001] [--out docs/screenshots]

Needs Cartly and the gateway running with real providers (for example `docker compose up`) on a
freshly reset demo, and Microsoft Edge or Google Chrome installed. Drives a headless browser over
the Chrome DevTools Protocol: real triage, real drafts, nothing scripted. Each screen is captured
twice by switching `prefers-color-scheme`, so light and dark show exactly the same data.

Afterwards, reset the demo data (`docker compose exec cartly python -m app.seed`).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from base64 import b64decode
from pathlib import Path

import httpx
import websockets

BROWSERS = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    "/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/microsoft-edge",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
]
WIDTH, HEIGHT, SCALE = 1440, 900, 2
SEEDED = 14


def find_browser() -> str:
    for path in BROWSERS:
        if Path(path).exists():
            return path
    raise SystemExit("No Edge or Chrome found. Install one, or add its path to BROWSERS.")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Page:
    """A minimal Chrome DevTools Protocol client for one tab."""

    def __init__(self, ws):
        self.ws = ws
        self.n = 0

    async def send(self, method: str, **params):
        self.n += 1
        await self.ws.send(json.dumps({"id": self.n, "method": method, "params": params}))
        while True:
            msg = json.loads(await self.ws.recv())
            if msg.get("id") == self.n:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error']}")
                return msg.get("result", {})

    async def js(self, expression: str):
        r = await self.send("Runtime.evaluate", expression=expression, awaitPromise=True, returnByValue=True)
        if "exceptionDetails" in r:
            raise RuntimeError(f"page script failed: {r['exceptionDetails'].get('text')} in {expression[:80]}")
        return r["result"].get("value")

    async def wait(self, condition: str, timeout: float = 30, what: str = "") -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if await self.js(f"Boolean({condition})"):
                return
            await asyncio.sleep(0.3)
        raise TimeoutError(f"timed out waiting for {what or condition}")

    async def click_text(self, selector: str, text: str) -> None:
        ok = await self.js(f"""(() => {{
            const el = [...document.querySelectorAll({json.dumps(selector)})]
              .find(e => e.textContent.includes({json.dumps(text)}));
            if (!el) return false; el.scrollIntoView({{block: "center"}}); el.click(); return true; }})()""")
        if not ok:
            raise RuntimeError(f"nothing to click: {selector} containing {text!r}")

    async def show(self, selector: str, block: str = "center") -> None:
        await self.js(f"document.querySelector({json.dumps(selector)})?.scrollIntoView({{block: {json.dumps(block)}}})")
        await asyncio.sleep(0.4)


async def capture(page: Page, out: Path, name: str) -> None:
    for scheme in ("light", "dark"):
        await page.send("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": scheme}])
        await asyncio.sleep(0.5)
        shot = await page.send("Page.captureScreenshot", format="png")
        (out / f"{name}-{scheme}.png").write_bytes(b64decode(shot["data"]))
        print(f"  saved {name}-{scheme}.png")
    await page.send("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": "light"}])


async def draft(page: Page, ready: str, tries: int = 4) -> None:
    """Ask for a draft and wait until `ready` holds. The free providers sometimes rate-limit:
    then wait and press the button again."""
    for attempt in range(tries):
        label = "Draft reply" if await page.js("[...document.querySelectorAll('button')]"
                                               ".some(b => b.textContent.trim() === 'Draft reply')") else "Regenerate"
        await page.click_text("button", label)
        try:
            await page.wait(f"({ready}) || document.querySelector('.reply .notice')", timeout=150, what="a draft")
        except TimeoutError:
            continue
        if await page.js(f"Boolean({ready})"):
            return
        print(f"  draft not ready (attempt {attempt + 1}); waiting 30 s")
        await asyncio.sleep(30)
    raise RuntimeError("couldn't get a usable draft; try again later")


async def open_email(page: Page, subject: str) -> None:
    await page.click_text(".item", subject)
    await page.wait(f"document.querySelector('.subject')?.textContent.includes({json.dumps(subject)})", what=subject)
    await asyncio.sleep(0.6)


async def run(app: str, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    with httpx.Client(base_url=app, timeout=10) as c:
        print("Waiting for triage to sort the inbox...")
        deadline = time.monotonic() + 600
        while c.get("/api/summary").json()["sorted"] < SEEDED:
            if time.monotonic() > deadline:
                raise SystemExit("triage didn't finish; is the gateway running with providers?")
            time.sleep(3)

    port = free_port()
    profile = tempfile.mkdtemp(prefix="cartly-shots-")
    browser = subprocess.Popen([find_browser(), "--headless=new", f"--remote-debugging-port={port}",
                                f"--user-data-dir={profile}", "--no-first-run", "--hide-scrollbars",
                                "--remote-allow-origins=*", "about:blank"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(100):
            try:
                tabs = httpx.get(f"http://127.0.0.1:{port}/json/list", timeout=1).json()
                url = next(t["webSocketDebuggerUrl"] for t in tabs if t["type"] == "page")
                break
            except (httpx.HTTPError, StopIteration):
                time.sleep(0.2)
        else:
            raise SystemExit("the browser didn't start")
        async with websockets.connect(url, max_size=64 * 1024 * 1024) as ws:
            page = Page(ws)
            await page.send("Emulation.setDeviceMetricsOverride", width=WIDTH, height=HEIGHT,
                            deviceScaleFactor=SCALE, mobile=False)
            await page.send("Page.navigate", url=f"{app}/#inbox")
            await page.wait("document.querySelectorAll('.item .team').length >= 8", what="tagged inbox")

            print("1. Inbox with tags")
            await open_email(page, "Phone cases")
            await capture(page, out, "1-inbox")

            print("2. Draft with 'Based on'")
            await draft(page, "document.querySelector('.based-on')")
            await page.show(".based-on")
            await capture(page, out, "2-draft")

            print("3-4. Approval card before and after")
            await open_email(page, "charged twice")
            await draft(page, "document.querySelector('.suggestion .btn-primary')")
            await page.show(".suggestions-wrap")
            await capture(page, out, "3-approval-before")
            await page.click_text(".suggestion .btn-primary", "Approve")
            await page.wait("document.querySelector('.suggestion.is-done') && "
                            "!document.querySelector('.draft-box')?.disabled", timeout=150, what="approval")
            await asyncio.sleep(1)
            await page.show(".suggestions-wrap")
            await capture(page, out, "4-approval-after")

            print("5. Customer card with 'What we know'")
            await open_email(page, "Wrong item")
            await page.wait("document.querySelector('.memory-block')", what="memory")
            await page.show(".customer .memory-block", block="start")
            await capture(page, out, "5-customer-memory")

            print("6. Overview")
            await page.send("Page.navigate", url=f"{app}/#overview")
            await page.wait("document.querySelector('.tile')", what="overview")
            await asyncio.sleep(1)
            await capture(page, out, "6-overview")

            print("7. Returns arriving")
            await page.click_text(".return .btn", "Mark received")
            await page.click_text(".return .btn", "Opened")
            await page.wait("document.querySelector('.return-suggestion')", what="refund card")
            await page.show(".returns-card", block="end")
            await capture(page, out, "7-returns")
    finally:
        browser.terminate()
        try:
            browser.wait(timeout=10)
        except subprocess.TimeoutExpired:
            browser.kill()
        shutil.rmtree(profile, ignore_errors=True)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--app", default=os.environ.get("CARTLY_URL", "http://127.0.0.1:8001"))
    ap.add_argument("--out", default=str(Path(__file__).resolve().parents[1] / "docs" / "screenshots"))
    args = ap.parse_args()
    asyncio.run(run(args.app.rstrip("/"), Path(args.out)))
    print("Done. Now reset the demo data.")


if __name__ == "__main__":
    sys.exit(main())
