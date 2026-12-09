"""Drive x.com in a visible browser window with a dedicated, persistent profile.

Two ways to get the browser:
- connect (default): the person opens Edge themselves (open_x_browser.bat) with
  a dedicated profile and a local debugging port; this code attaches, works in
  a new tab, and leaves the window open. Signing in is ordinary browsing.
- launch: this code starts the browser itself (used by tests and --login).

Chromium (Edge/Chrome 136+) refuses remote control of the everyday default
profile, so the dedicated profile is required either way.
This code never types passwords and does not try to hide automation or solve
verification challenges: when X asks for verification, it pauses and waits
for the person.

All page selectors are in SELECTORS so an X layout change is fixed in one place.
"""

import re
import sys
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urljoin

from .publisher import DriverError, LoginRequired


class BrowserNotOpen(RuntimeError):
    """Connect mode: no browser is listening on the debugging port."""

BASE_URL = "https://x.com"

SELECTORS = {
    "dialog": '[role="dialog"]',
    "textarea": '[data-testid="tweetTextarea_0"]',
    "file_input": 'input[data-testid="fileInput"]',
    "post_button": '[data-testid="tweetButton"]',
    "inline_button": '[data-testid="tweetButtonInline"]',
    "upload_progress": '[role="progressbar"]',
    "toast_link": '[data-testid="toast"] a[href*="/status/"]',
    "profile_link": '[data-testid="AppTabBar_Profile_Link"]',
    "article": 'article[data-testid="tweet"]',
    "article_link": 'a[href*="/status/"]:has(time)',
}

LOGIN_PATHS = ("/login", "/i/flow/login", "/i/flow/signup", "/logout")
CHALLENGE_PATHS = ("/account/access", "/i/flow/consent", "/account/login_challenge")
URL_PATTERN = re.compile(r"https?://\S+")


def _normalize(text: str) -> str:
    """Comparable form: X shows links without scheme, so drop schemes."""
    text = re.sub(r"https?://(www\.)?", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _wanted(text: str) -> str:
    """Text as X likely displays it: links shortened to about 23 characters."""
    shortened = URL_PATTERN.sub(lambda m: re.sub(r"https?://(www\.)?", "", m.group(0))[:23], text)
    return _normalize(shortened)[:60]


class PlaywrightXDriver:
    def __init__(
        self, profile_dir: str | Path, *, base_url: str = BASE_URL, channel: str | None = "msedge",
        cdp_url: str | None = None,
        headless: bool = False, pause: Callable[[str], None] = lambda message: input(message),
        action_timeout_s: float = 30, upload_timeout_s: float = 600, confirm_timeout_s: float = 20,
    ) -> None:
        self.profile_dir = Path(profile_dir)
        self.base_url = base_url.rstrip("/")
        self.channel = channel
        self.cdp_url = cdp_url
        self.headless = headless
        self.pause = pause
        self.action_ms = action_timeout_s * 1000
        self.upload_ms = upload_timeout_s * 1000
        self.confirm_ms = confirm_timeout_s * 1000
        self._button = None

    # ----- lifecycle -----------------------------------------------------------
    def __enter__(self) -> "PlaywrightXDriver":
        from playwright.sync_api import sync_playwright  # imported lazily: optional dependency

        self._playwright = sync_playwright().start()
        try:
            if self.cdp_url:
                try:
                    self._browser = self._playwright.chromium.connect_over_cdp(self.cdp_url)
                except Exception:
                    raise BrowserNotOpen(
                        "Could not reach the X browser window. Double-click open_x_browser.bat in the project "
                        "folder (close any other window of that X browser first), then run this again.") from None
                self.context = self._browser.contexts[0] if self._browser.contexts else self._browser.new_context()
                self.page = self.context.new_page()  # our own tab; the person's tabs are left alone
            else:
                self.profile_dir.mkdir(parents=True, exist_ok=True)
                self._browser = None
                self.context = self._playwright.chromium.launch_persistent_context(
                    str(self.profile_dir), channel=self.channel, headless=self.headless,
                    viewport={"width": 1280, "height": 900},
                    chromium_sandbox=sys.platform == "win32",  # keep the sandbox; Linux CI runs as root
                )
                self.page = self.context.pages[0] if self.context.pages else self.context.new_page()
        except Exception:
            self._playwright.stop()
            raise
        self.context.set_default_timeout(self.action_ms)
        return self

    def __exit__(self, *exc) -> None:
        try:
            if self._browser is not None:
                self.page.close()  # close only our tab; the person's window stays open
            else:
                self.context.close()
        finally:
            self._playwright.stop()

    # ----- XDriver interface -----------------------------------------------------
    def open_login(self) -> None:
        self.page.goto(f"{self.base_url}/login")

    def ensure_logged_in(self) -> None:
        self._goto("/home")
        try:
            self.page.wait_for_selector(SELECTORS["profile_link"], timeout=self.action_ms)
        except Exception:
            raise LoginRequired("Not signed in to X in the X browser window. Sign in there, then run this again.") from None

    def prepare_post(self, text: str, media_path: str | None) -> None:
        self._goto("/compose/post")
        scope = self.page.locator(SELECTORS["dialog"]).last
        self._type(scope.locator(SELECTORS["textarea"]).first, text)
        if media_path:
            scope.locator(SELECTORS["file_input"]).first.set_input_files(media_path)
        self._button = self._wait_enabled(scope.locator(SELECTORS["post_button"]).first,
                                          self.upload_ms if media_path else self.action_ms)

    def prepare_reply(self, post_url: str, text: str) -> None:
        self._goto(post_url)
        self._type(self.page.locator(SELECTORS["textarea"]).first, text)
        self._button = self._wait_enabled(self.page.locator(SELECTORS["inline_button"]).first, self.action_ms)

    def submit(self) -> None:
        if self._button is None:
            raise RuntimeError("Nothing prepared to submit.")
        button, self._button = self._button, None
        button.click()

    def confirm_url(self, text: str, known_urls: tuple[str, ...] = ()) -> str | None:
        """Toast link first; else the reloaded current page (replies); else the profile."""
        try:
            link = self.page.wait_for_selector(SELECTORS["toast_link"], timeout=self.confirm_ms)
            href = link.get_attribute("href") if link else None
            if href:
                return urljoin(self.base_url + "/", href)
        except Exception:
            pass
        here = self.page.url
        found = self._find_on(here, text, known_urls, skip_first="/status/" in here)  # skip the post replied to
        if found:
            return found
        try:
            profile = self.page.locator(SELECTORS["profile_link"]).first.get_attribute("href")
        except Exception:
            return None
        return self._find_on(urljoin(self.base_url + "/", profile), text, known_urls) if profile else None

    # ----- helpers -------------------------------------------------------------
    def _goto(self, path_or_url: str) -> None:
        url = path_or_url if path_or_url.startswith("http") else f"{self.base_url}{path_or_url}"
        for _ in range(3):
            try:
                self.page.goto(url, wait_until="domcontentloaded")
            except Exception as exc:
                raise DriverError(f"Could not open {url}: {type(exc).__name__}") from None
            if not self._interrupted():
                return
        raise LoginRequired("X keeps asking for verification; finish it in the window and try again.")

    def _interrupted(self) -> bool:
        """True after a verification pause (the caller reopens its page)."""
        path = self.page.url.removeprefix(self.base_url)
        if path.startswith(CHALLENGE_PATHS):
            self.pause("X is asking for verification. Complete it in the browser window, then press Enter... ")
            return True
        if path.startswith(LOGIN_PATHS):
            raise LoginRequired("X shows the sign-in page. Sign in in the X browser window, then run this again.")
        return False

    def _type(self, box, text: str) -> None:
        try:
            box.wait_for(state="visible", timeout=self.action_ms)
            box.click()
            self.page.keyboard.insert_text(text)
        except Exception as exc:
            raise DriverError(f"Could not fill the post box: {type(exc).__name__}") from None

    def _wait_enabled(self, button, timeout_ms: float):
        try:
            button.wait_for(state="visible", timeout=self.action_ms)
            self.page.wait_for_function(
                "el => el.getAttribute('aria-disabled') !== 'true' && !el.disabled",
                arg=button.element_handle(), timeout=timeout_ms,
            )
        except Exception as exc:
            raise DriverError(f"Post button did not become ready (upload or text problem): {type(exc).__name__}") from None
        return button

    def _find_on(self, url: str, text: str, known_urls: tuple[str, ...], *, skip_first: bool = False) -> str | None:
        """Look for the text among the posts on a page (newest first on profiles)."""
        try:
            self.page.goto(url, wait_until="domcontentloaded")
            self.page.wait_for_selector(SELECTORS["article"], timeout=self.confirm_ms)
            articles = self.page.locator(SELECTORS["article"]).all()
            wanted = _wanted(text)
            for article in articles[1 if skip_first else 0:][:20]:
                if wanted and wanted in _normalize(article.inner_text()):
                    href = article.locator(SELECTORS["article_link"]).first.get_attribute("href")
                    found = urljoin(self.base_url + "/", href) if href else None
                    if found and found not in known_urls:  # never reuse a post matched earlier
                        return found
        except Exception:
            return None
        return None
