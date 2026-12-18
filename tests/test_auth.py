"""Editor login: password hashing, session cookies, the API gate and the start-up rule."""

import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from ai_power_social_news_platform.api import auth
from ai_power_social_news_platform.api.app import create_app
from ai_power_social_news_platform.api.__main__ import main as api_main

PASSWORD = "correct horse battery"
SECRET = "s" * 48


class FakeStore:
    reviewer = "Rui"

    def summary(self):
        return {"ok": True}


def client(auth_config=None, **kw):
    return TestClient(create_app(store=FakeStore(), auth=auth_config, edge=object(), dreamina=object()), **kw)


class PasswordAndSessionTests(unittest.TestCase):
    def test_hash_roundtrip_and_format(self):
        stored = auth.hash_password(PASSWORD)
        self.assertNotIn("$", stored)          # safe inside a docker compose .env
        self.assertTrue(auth.check_password(PASSWORD, stored))
        self.assertFalse(auth.check_password(PASSWORD + "x", stored))
        self.assertNotEqual(stored, auth.hash_password(PASSWORD))  # salted

    def test_short_password_refused(self):
        with self.assertRaises(ValueError):
            auth.hash_password("short")

    def test_session_signature_and_expiry(self):
        token = auth.sign_session(SECRET, now=1000, seconds=60)
        self.assertTrue(auth.session_valid(token, SECRET, now=1059))
        self.assertFalse(auth.session_valid(token, SECRET, now=1061))
        self.assertFalse(auth.session_valid(token, "t" * 48, now=1000))
        body, mac = token.split(".")
        self.assertFalse(auth.session_valid(body + "x." + mac, SECRET, now=1000))
        for junk in (None, "", "a", "a.b.c", "!!.??"):
            self.assertFalse(auth.session_valid(junk, SECRET))

    def test_throttle(self):
        t = auth.Throttle(per_client=2, overall=3, window=10)
        t.fail("a", now=0); t.fail("a", now=1)
        self.assertTrue(t.blocked("a", now=2))
        self.assertFalse(t.blocked("b", now=2))
        t.fail("b", now=3)
        self.assertTrue(t.blocked("c", now=4))     # everyone together
        self.assertFalse(t.blocked("a", now=12))   # the window passed

    def test_config_rules(self):
        self.assertIsNone(auth.auth_from_settings("", ""))
        with self.assertRaises(ValueError):
            auth.auth_from_settings(auth.hash_password(PASSWORD), "")
        with self.assertRaises(ValueError):
            auth.auth_from_settings("plain-text-password", SECRET)
        with self.assertRaises(ValueError):
            auth.require_auth_off_loopback("0.0.0.0", None)
        auth.require_auth_off_loopback("127.0.0.1", None)


class ApiGateTests(unittest.TestCase):
    def setUp(self):
        self.config = auth.AuthConfig(auth.hash_password(PASSWORD), SECRET)

    def test_open_without_login_configured(self):
        with client() as c:
            self.assertEqual(c.get("/api/health").status_code, 200)
            self.assertEqual(c.get("/api/auth/status").json(), {"auth_required": False, "logged_in": True})

    def test_login_flow(self):
        with client(self.config, base_url="https://desk.example.com") as c:
            self.assertEqual(c.get("/api/ping").status_code, 200)
            self.assertEqual(c.get("/api/health").status_code, 401)
            self.assertEqual(c.get("/api/summary").status_code, 401)
            self.assertEqual(c.post("/api/trends/refresh").status_code, 401)
            self.assertFalse(c.get("/api/auth/status").json()["logged_in"])
            self.assertEqual(c.post("/api/auth/login", json={"password": "wrong"}).status_code, 401)
            r = c.post("/api/auth/login", json={"password": PASSWORD})
            self.assertEqual(r.status_code, 204)
            cookie = r.headers["set-cookie"].lower()
            for flag in ("httponly", "samesite=lax", "secure"):
                self.assertIn(flag, cookie)
            self.assertEqual(c.get("/api/health").json()["reviewer"], "Rui")
            self.assertTrue(c.get("/api/auth/status").json()["logged_in"])
            c.post("/api/auth/logout")
            self.assertEqual(c.get("/api/health").status_code, 401)

    def test_forged_cookie_refused(self):
        with client(self.config) as c:
            c.cookies.set(auth.COOKIE, auth.sign_session("x" * 48))
            self.assertEqual(c.get("/api/health").status_code, 401)

    def test_guessing_is_throttled(self):
        with client(self.config) as c:
            codes = [c.post("/api/auth/login", json={"password": f"guess {i}"}).status_code for i in range(11)]
            self.assertEqual(codes[:10], [401] * 10)
            self.assertEqual(codes[10], 429)
            self.assertEqual(c.post("/api/auth/login", json={"password": PASSWORD}).status_code, 429)


class StartupTests(unittest.TestCase):
    def test_api_refuses_public_host_without_login(self):
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, {"DATABASE_URL_API": "postgresql://x",
                                                                          "REVIEWER_NAME": "Rui"}, clear=True), \
                patch("ai_power_social_news_platform.api.__main__.uvicorn.run") as run:
            err = io.StringIO()
            with redirect_stderr(err):
                code = api_main(["--host", "0.0.0.0", "--env-file", str(Path(d) / "none.env")])
            self.assertEqual(code, 1)
            self.assertIn("without a login", err.getvalue())
            run.assert_not_called()

    def test_api_starts_on_public_host_with_login(self):
        env = {"DATABASE_URL_API": "postgresql://x", "REVIEWER_NAME": "Rui",
               "NEWSDESK_PASSWORD_HASH": auth.hash_password(PASSWORD), "NEWSDESK_SESSION_SECRET": SECRET}
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, env, clear=True), \
                patch("ai_power_social_news_platform.api.__main__.uvicorn.run") as run:
            self.assertEqual(api_main(["--host", "0.0.0.0", "--behind-proxy",
                                       "--env-file", str(Path(d) / "none.env")]), 0)
            _, kwargs = run.call_args
            self.assertEqual((kwargs["host"], kwargs["proxy_headers"], kwargs["forwarded_allow_ips"]),
                             ("0.0.0.0", True, "*"))

    def test_set_password_writes_env_without_echo(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / ".env"
            path.write_text("X_BEARER_TOKEN=keep\nNEWSDESK_SESSION_SECRET=old\n", encoding="utf-8")
            out = io.StringIO()
            with patch("getpass.getpass", side_effect=[PASSWORD, PASSWORD]), patch("sys.stdout", out):
                self.assertEqual(auth.main(["set-password", "--env-file", str(path)]), 0)
            text = path.read_text(encoding="utf-8")
            self.assertIn("X_BEARER_TOKEN=keep", text)
            self.assertNotIn("NEWSDESK_SESSION_SECRET=old", text)
            self.assertNotIn(PASSWORD, text + out.getvalue())
            from ai_power_social_news_platform.config import read_env_file
            values = read_env_file(path)
            self.assertTrue(auth.check_password(PASSWORD, values["NEWSDESK_PASSWORD_HASH"]))
            self.assertGreaterEqual(len(values["NEWSDESK_SESSION_SECRET"]), 32)

    def test_mismatched_passwords_refused(self):
        with patch("getpass.getpass", side_effect=[PASSWORD, PASSWORD + "!"]), redirect_stderr(io.StringIO()):
            self.assertEqual(auth.main(["hash-password"]), 1)


if __name__ == "__main__":
    unittest.main()
