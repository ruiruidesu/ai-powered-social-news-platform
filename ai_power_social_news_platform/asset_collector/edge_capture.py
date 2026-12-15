"""Capture a page in the editor's own Edge window (the one open_x_browser.bat opens).

For sites that show the automated collector a bot check. The editor's Edge is a
normal browser that a person uses: `open_page` opens the page there in a new
tab; if the site asks for a human check, the editor answers it themselves. Once
the page shows, `capture` screenshots that tab (and each quoted line, highlighted)
the way the collector does. Nothing here answers or hides from a check: if the
tab still shows one, capture refuses and says so.

Attached over the DevTools port, like the Post Creator; the window and the
editor's tabs stay open, only the connection is closed.
"""

from contextlib import contextmanager
from typing import Any, Iterator
from urllib.parse import urlsplit

from ..evidence_provider.gemini_verifier import canonical_url, public_http_url
from .gather import BOT_CHECK_TITLES, EdgeRenderer, PageShots

CDP_URL = "http://127.0.0.1:9333"   # open_x_browser.bat starts Edge with this DevTools port


class EdgeNotOpen(RuntimeError):
    """The editor's Edge window is not running (or not with the DevTools port)."""


class PageNotOpen(RuntimeError):
    """No tab in the editor's Edge shows the page."""


class StillChecking(RuntimeError):
    """The tab still shows the site's human check."""


@contextmanager
def _edge(cdp_url: str) -> Iterator[Any]:
    from playwright.sync_api import sync_playwright

    pw = sync_playwright().start()
    try:
        try:
            browser = pw.chromium.connect_over_cdp(cdp_url, timeout=8_000)
        except Exception:
            raise EdgeNotOpen("Your Edge window is not open. Double-click open_x_browser.bat in the project "
                              "folder, then try again.") from None
        yield browser
    finally:
        pw.stop()   # disconnects; never browser.close(), which would close the editor's window


def _match(tab: str, want: str) -> int:
    """2: the page itself; 1: the same page under a language prefix (openai.com/zh-Hans-CN/index/...); 0: no."""
    if canonical_url(tab) == canonical_url(want):
        return 2
    pt, pw = urlsplit(tab), urlsplit(want)
    host = lambda p: (p.hostname or "").removeprefix("www.")   # noqa: E731
    if host(pt) != host(pw):
        return 0
    t, w = pt.path.rstrip("/"), pw.path.rstrip("/")
    return 2 if t == w else 1 if w and t.endswith(w) else 0


def open_page(url: str, cdp_url: str = CDP_URL) -> None:
    """Open the page in a new tab of the editor's Edge and bring it to the front."""
    if not public_http_url(url):
        raise ValueError("not a public web address")
    with _edge(cdp_url) as browser:
        context = browser.contexts[0] if browser.contexts else browser.new_context()
        page = context.new_page()
        # The video is in English: ask for the English page, so the quoted lines are on it.
        page.set_extra_http_headers({"Accept-Language": "en-US,en;q=0.9"})
        page.bring_to_front()
        try:
            page.goto(url, wait_until="commit", timeout=20_000)
        except Exception:
            pass   # the tab is open; the editor sees what the site answered


def capture(url: str, quotes: list[str], cdp_url: str = CDP_URL) -> PageShots:
    """Screenshot the editor's tab showing `url`, and each quote highlighted (None where not found)."""
    with _edge(cdp_url) as browser:
        tabs = sorted(((_match(p.url, url), i, p) for i, p in enumerate(p for c in browser.contexts for p in c.pages)),
                      key=lambda t: t[:2])
        tabs = [t for t in tabs if t[0]]
        if not tabs:
            raise PageNotOpen("The page is not open in your Edge window. Click “Open in my Edge” first.")
        page = tabs[-1][2]   # the page itself before a translated copy, else the last one
        title = page.title()
        if any(t in title.lower() for t in BOT_CHECK_TITLES):
            raise StillChecking("The page still shows the site's check. Finish it in Edge, wait for the page, "
                                "then capture again.")
        page.bring_to_front()
        page.evaluate("window.scrollTo({left: 0, top: 0, behavior: 'instant'})")
        page.wait_for_timeout(500)
        top = page.screenshot()
        shots = {q: EdgeRenderer._highlight(page, q) for q in quotes}
        page.evaluate("window.scrollTo({left: 0, top: 0, behavior: 'instant'})")
        return PageShots(top, shots, title)
