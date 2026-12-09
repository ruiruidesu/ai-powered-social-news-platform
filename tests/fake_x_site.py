"""A tiny local imitation of the x.com pages Post Creator touches.

It mirrors only the data-testid hooks the driver uses, so the browser flow can
be tested end to end without an X account. Knobs simulate failures.
"""

import json
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

USER = "demo_user"


@dataclass
class FakeXState:
    logged_in: bool = True
    posts: list[dict] = field(default_factory=list)
    challenge_once: bool = False      # /home redirects to a verification page once
    broken_compose_loads: int = 0     # next N compose pages load without the dialog
    lost_confirmation: bool = False   # no toast, and new posts hidden from the profile
    hide_toast: bool = False          # no toast, but new posts still appear on the profile

    def add(self, text: str, media: str | None, reply_to: str | None) -> dict:
        post = {"id": str(1000 + len(self.posts)), "text": text, "media": media, "reply_to": reply_to}
        self.posts.append(post)
        return post


NAV = f'<nav><a data-testid="AppTabBar_Profile_Link" href="/{USER}">Profile</a></nav>'

COMPOSER_JS = """
<script>
function setup(scope, buttonId, replyTo) {
  const box = scope.querySelector('[data-testid="tweetTextarea_0"]');
  const button = scope.querySelector('[data-testid="' + buttonId + '"]');
  const file = scope.querySelector('[data-testid="fileInput"]');
  let uploading = false, media = null;
  const update = () => button.setAttribute('aria-disabled',
      (uploading || !box.innerText.trim()) ? 'true' : 'false');
  box.addEventListener('input', update);
  if (file) file.addEventListener('change', () => {
    uploading = true; update();
    const bar = document.createElement('div'); bar.setAttribute('role', 'progressbar'); scope.appendChild(bar);
    setTimeout(() => { uploading = false; media = file.files[0].name; bar.remove(); update(); }, 700);
  });
  button.addEventListener('click', async () => {
    if (button.getAttribute('aria-disabled') === 'true') return;
    const response = await fetch('/api/post', {method: 'POST',
      body: JSON.stringify({text: box.innerText, media, reply_to: replyTo})});
    const data = await response.json();
    box.innerText = ''; update();
    if (data.toast) {
      const toast = document.createElement('div'); toast.setAttribute('data-testid', 'toast');
      toast.innerHTML = 'Your post was sent. <a href="/USER/status/' + data.id + '">View</a>';
      document.body.appendChild(toast);
    }
  });
}
</script>
""".replace("USER", USER)


def page(body: str) -> bytes:
    return f"<!doctype html><html><head>{COMPOSER_JS}</head><body>{NAV}{body}</body></html>".encode()


def article(post: dict) -> str:
    return (f'<article data-testid="tweet"><div>{post["text"]}</div>'
            f'<a href="/{USER}/status/{post["id"]}"><time>now</time></a></article>')


def make_handler(state: FakeXState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send(self, body: bytes, status: int = 200, content_type: str = "text/html") -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def redirect(self, location: str) -> None:
            self.send_response(302)
            self.send_header("Location", location)
            self.end_headers()

        def do_GET(self):
            path = self.path.split("?")[0]
            if path in ("/login", "/i/flow/login", "/account/access"):
                return self.send(b"<html><body>Sign in / verify</body></html>")
            if not state.logged_in:
                return self.redirect("/i/flow/login")
            if path == "/home" and state.challenge_once:
                state.challenge_once = False
                return self.redirect("/account/access")
            if path == "/home":
                return self.send(page("<main>Home timeline</main>"))
            if path == "/compose/post":
                if state.broken_compose_loads > 0:
                    state.broken_compose_loads -= 1
                    return self.send(page("<main>Something went wrong</main>"))
                return self.send(page(
                    '<main>Home</main><div role="dialog" id="d">'
                    '<div contenteditable="true" data-testid="tweetTextarea_0"></div>'
                    '<input type="file" data-testid="fileInput">'
                    '<div role="button" data-testid="tweetButton" aria-disabled="true">Post</div></div>'
                    '<script>setup(document.getElementById("d"), "tweetButton", null)</script>'))
            if path == f"/{USER}":
                visible = [p for p in state.posts if not p["reply_to"] and not p.get("hidden")]
                return self.send(page("".join(article(p) for p in reversed(visible))))
            if path.startswith(f"/{USER}/status/"):
                post_id = path.rsplit("/", 1)[-1]
                post = next((p for p in state.posts if p["id"] == post_id), None)
                if post is None:
                    return self.send(b"not found", 404)
                replies = "".join(article(p) for p in state.posts if p["reply_to"] == post_id and not p.get("hidden"))
                return self.send(page(
                    article(post) + replies + '<div id="r"><div contenteditable="true" data-testid="tweetTextarea_0"></div>'
                    '<div role="button" data-testid="tweetButtonInline" aria-disabled="true">Reply</div></div>'
                    f'<script>setup(document.getElementById("r"), "tweetButtonInline", "{post_id}")</script>'))
            return self.send(b"not found", 404)

        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            post = state.add(data["text"], data.get("media"), data.get("reply_to"))
            post["hidden"] = state.lost_confirmation
            body = json.dumps({"id": post["id"], "toast": not (state.lost_confirmation or state.hide_toast)}).encode()
            return self.send(body, content_type="application/json")

    return Handler


class FakeXSite:
    def __init__(self) -> None:
        self.state = FakeXState()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.state))
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def __enter__(self) -> "FakeXSite":
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc) -> None:
        self.server.shutdown()
        self.server.server_close()
