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

Which post was just made is read from X's own answer to the click (the CreateTweet /
CreateNoteTweet request the page sends): it carries the new post's id. Matching text on the
page is only the fallback for when that answer is not seen.
"""

import re
import sys
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urljoin

from .publisher import DriverError, LoginRequired, PostRefused


class BrowserNotOpen(RuntimeError):
    """Connect mode: no browser is listening on the debugging port."""

BASE_URL = "https://x.com"

SELECTORS = {
    # X's web UI as of Dec 2026 dropped most data-testid attributes; each entry matches the new page
    # first and the older one after the comma (the fake site in tests uses the older one).
    "dialog": '[role="dialog"]',
    "textarea": ("textarea[placeholder='Post your reply'], textarea[aria-label=\"What's happening?\"], "
                 "textarea[placeholder=\"What's happening?\"], [data-testid='tweetTextarea_0']"),
    "file_input": 'input[type="file"][accept*="video"], input[data-testid="fileInput"]',
    # buttons by their accessible name (the new UI has no ids); a tuple is "any of these" (Locator.or_)
    "post_button": ('role=button[name="Post"s]', '[data-testid="tweetButton"]'),
    "inline_button": ('main >> role=button[name="Reply"s]', '[data-testid="tweetButtonInline"]'),
    "upload_progress": '[role="progressbar"]',
    "toast_link": '[data-testid="toast"] a[href*="/status/"], [role="alert"] a[href*="/status/"], [role="status"] a[href*="/status/"]',
    "profile_link": 'nav a[aria-label="Profile"], [data-testid="AppTabBar_Profile_Link"]',
    "article": 'main article, article[data-testid="tweet"]',
    # the post's own link: the timestamp (no <time> in the new UI), not analytics/quotes/media links
    "article_link": 'a[href*="/status/"]:not([href*="/analytics"]):not([href*="/quotes"]):not([href*="/photo/"])'
                    ':not([href*="/video/"]):not([href*="/history"]), a[href*="/status/"]:has(time)',
}

LOGIN_PATHS = ("/login", "/i/flow/login", "/i/flow/signup", "/logout")
CHALLENGE_PATHS = ("/account/access", "/i/flow/consent", "/account/login_challenge")
URL_PATTERN = re.compile(r"https?://\S+")
# The requests X's page sends when Post / Reply is clicked (GraphQL operation names in its URL).
CREATE_OPERATIONS = ("CreateTweet", "CreateNoteTweet")


def _is_create(response) -> bool:
    request = response.request
    return request.method == "POST" and any(f"/{op}" in request.url.split("?")[0] for op in CREATE_OPERATIONS)


def _find_key(value, key: str):
    """The first value stored under `key` anywhere in a JSON tree (depth first)."""
    if isinstance(value, dict):
        if key in value:
            return value[key]
        children = value.values()
    elif isinstance(value, list):
        children = value
    else:
        return None
    for child in children:
        found = _find_key(child, key)
        if found is not None:
            return found
    return None


def created_post(payload) -> tuple[str | None, str | None, str | None]:
    """(post id, author's screen name, X's error) from X's answer to CreateTweet/CreateNoteTweet."""
    result = _find_key(payload, "tweet_results")
    result = result.get("result") if isinstance(result, dict) else None
    if isinstance(result, dict) and isinstance(result.get("tweet"), dict):  # visibility wrapper
        result = result["tweet"]
    post_id = result.get("rest_id") if isinstance(result, dict) else None
    post_id = str(post_id) if post_id and str(post_id).isdigit() else None
    screen = _find_key(result, "screen_name") if post_id else None
    errors = payload.get("errors") if isinstance(payload, dict) else None
    error = None
    if errors and isinstance(errors, list):
        first = errors[0] if isinstance(errors[0], dict) else {}
        error = str(first.get("message") or "error")[:200]
    return post_id, screen if isinstance(screen, str) else None, error


def _any(scope, key: str):
    """The first element matching any of SELECTORS[key] (new X page or older one)."""
    sel = SELECTORS[key]
    if isinstance(sel, str):
        return scope.locator(sel).first
    loc = scope.locator(sel[0])
    for alt in sel[1:]:
        loc = loc.or_(scope.locator(alt))
    return loc.first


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
        self._created: tuple[str | None, str | None, str | None] | None = None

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
        self._button = self._wait_enabled(_any(scope, "post_button"),
                                          self.upload_ms if media_path else self.action_ms)

    def prepare_reply(self, post_url: str, text: str) -> None:
        self._goto(post_url)
        self._type(self.page.locator(SELECTORS["textarea"]).first, text)
        self._button = self._wait_enabled(_any(self.page, "inline_button"), self.action_ms)

    def submit(self) -> None:
        if self._button is None:
            raise RuntimeError("Nothing prepared to submit.")
        button, self._button = self._button, None
        self._created = None
        clicked = False
        try:
            with self.page.expect_response(_is_create, timeout=self.confirm_ms) as answer:
                button.click()
                clicked = True
            self._created = created_post(answer.value.json())
        except Exception:
            if not clicked:   # the click itself failed: nothing was posted
                raise
            # clicked, but X's answer was not seen or not readable: confirm_url falls back to the page

    def confirm_url(self, text: str, known_urls: tuple[str, ...] = ()) -> str | None:
        """X's answer to the click first; else the toast link; else the reloaded current page
        (replies); else the profile."""
        post_id, screen, error = self._created or (None, None, None)
        if post_id:
            if not screen:
                try:
                    screen = (self.page.locator(SELECTORS["profile_link"]).first.get_attribute("href") or "").strip("/")
                except Exception:
                    screen = ""
            url = f"{self.base_url}/{screen or 'i'}/status/{post_id}"
            if url not in known_urls:
                return url
        elif error:
            raise PostRefused(f"X did not create the post: {error}")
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
                first = (str(exc).strip().splitlines() or [""])[0][:200]   # e.g. net::ERR_... ; never page content
                raise DriverError(f"Could not open {url}: {type(exc).__name__}: {first}") from None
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
            # X may show a link as a preview card instead of its text: then match the rest of the text
            bare = _normalize(URL_PATTERN.sub("", text)) if URL_PATTERN.search(text) else ""
            # A new post's id is larger than every post made before it (X ids grow with time): a post
            # older than the ones this publication already made can't be the one just posted.
            floor = max((int(m.group(1)) for u in known_urls if (m := re.search(r"/status/(\d+)", u))), default=0)
            for article in articles[1 if skip_first else 0:][:20]:
                shown = _normalize(article.inner_text())
                if (wanted and wanted in shown) or (bare and bare in shown):
                    href = article.locator(SELECTORS["article_link"]).first.get_attribute("href")
                    found = urljoin(self.base_url + "/", href) if href else None
                    m = re.search(r"/status/(\d+)", found or "")
                    if found and found not in known_urls and m and int(m.group(1)) > floor:
                        return found
        except Exception:
            return None
        return None
