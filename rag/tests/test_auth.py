"""Sign in with Apple: token checks, the approved list, session tokens and the handler routes.
Apple's keys are replaced by a key made here, so nothing leaves the machine."""

from __future__ import annotations

import json
import time
import unittest
from unittest import mock

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from mechanic_rag import auth
from mechanic_rag.app import handler as h

from test_app_handler import FakeEngine, FakeLemon

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER = rsa.generate_private_key(public_exponent=65537, key_size=2048)
APP = "com.pradeepsanbuilds.mechanic"


class FakeKeys:
    """Stands in for jwt.PyJWKClient over Apple's published keys."""

    def get_signing_key_from_jwt(self, token):
        return mock.Mock(key=KEY.public_key())


def apple_token(sub="001.abc", email="tester@example.com", aud=APP, iss=auth.APPLE_ISSUER, ttl=600, key=KEY):
    now = int(time.time())
    claims = {"iss": iss, "aud": aud, "sub": sub, "iat": now, "exp": now + ttl}
    if email:
        claims["email"] = email
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": "test"})


class FakeStore:
    def __init__(self):
        self.files = {}

    def get_json(self, key):
        return self.files.get(key)

    def put_json(self, key, value):
        self.files[key] = value


class AuthTest(unittest.TestCase):
    def setUp(self):
        self.people = "tester@example.com\n001.hidden"
        ssm = mock.Mock()
        ssm.get_parameter.side_effect = lambda Name, **kw: {"Parameter": {"Value": self.people}}
        for p in (mock.patch.dict("os.environ", {"SESSION_SECRET": "s3cret"}),
                  mock.patch.object(auth, "_ssm", return_value=ssm),
                  mock.patch.object(auth, "_list_cache", (0.0, frozenset()))):
            p.start()
            self.addCleanup(p.stop)
        auth._secret.cache_clear()
        self.addCleanup(auth._secret.cache_clear)

    def test_genuine_token_is_accepted(self):
        claims = auth.verify_apple(apple_token(), FakeKeys())
        self.assertEqual((claims["sub"], claims["email"]), ("001.abc", "tester@example.com"))

    def test_bad_tokens_are_refused(self):
        for bad in (apple_token(aud="com.someone.else"), apple_token(iss="https://evil.example"),
                    apple_token(ttl=-3600), apple_token(key=OTHER), "not-a-token", ""):
            with self.assertRaises(auth.AuthError):
                auth.verify_apple(bad, FakeKeys())

    def test_approved_person_gets_a_session(self):
        out = auth.sign_in_apple({"identity_token": apple_token(email="Tester@Example.com"), "name": "Sam"},
                                 FakeStore(), FakeKeys())
        self.assertEqual((out["email"], out["name"]), ("tester@example.com", "Sam"))
        user = auth.session_user(out["token"])
        self.assertEqual(user["email"], "tester@example.com")

    def test_hidden_email_can_be_approved_by_apple_id(self):
        out = auth.sign_in_apple({"identity_token": apple_token(sub="001.hidden", email="x1@privaterelay.appleid.com")},
                                 None, FakeKeys())
        self.assertTrue(out["token"])

    def test_not_approved_is_refused_and_noted(self):
        store = FakeStore()
        for _ in range(2):
            with self.assertRaises(auth.NotInvited) as e:
                auth.sign_in_apple({"identity_token": apple_token(sub="001.new", email="new@example.com"),
                                    "name": "New Person"}, store, FakeKeys())
        self.assertEqual(e.exception.email, "new@example.com")
        (rec,) = store.files.values()
        self.assertEqual((rec["email"], rec["name"], rec["count"]), ("new@example.com", "New Person", 2))

    def test_star_lets_in_any_apple_sign_in(self):
        self.people = "tester@example.com\n*"
        out = auth.sign_in_apple({"identity_token": apple_token(sub="001.new", email="ab12@privaterelay.appleid.com")},
                                 None, FakeKeys())
        self.assertEqual(auth.session_user(out["token"])["email"], "ab12@privaterelay.appleid.com")
        with self.assertRaises(auth.AuthError):  # still has to be a genuine Apple sign-in for this app
            auth.sign_in_apple({"identity_token": apple_token(aud="com.someone.else")}, None, FakeKeys())

    def test_nobody_gets_in_without_a_list(self):
        self.people = ""
        with self.assertRaises(auth.NotInvited):
            auth.sign_in_apple({"identity_token": apple_token()}, None, FakeKeys())

    def test_removed_person_is_locked_out_within_a_minute(self):
        token = auth.make_session("001.abc", "tester@example.com")
        auth.session_user(token)
        self.people = "someone.else@example.com"
        auth.session_user(token)  # the cached list still has them...
        with mock.patch.object(auth, "_list_cache", (time.time() - auth.LIST_TTL - 1, auth._list_cache[1])):
            with self.assertRaises(auth.NotInvited):  # ...until it is read again
                auth.session_user(token)

    def test_forged_or_expired_sessions_are_refused(self):
        token = auth.make_session("001.abc", "tester@example.com")
        v, body, sig = token.split(".")
        forged = json.loads(auth._unb64(body)) | {"email": "boss@example.com"}
        for bad in (f"{v}.{auth._b64(json.dumps(forged).encode())}.{sig}", token[:-2] + "xx", "junk", "",
                    auth.make_session("001.abc", "tester@example.com", now=time.time() - 61 * 86400)):
            with self.assertRaises(auth.AuthError):
                auth.session_user(bad)


def event(method, path, body=None, headers=None):
    return {"rawPath": path, "requestContext": {"http": {"method": method}}, "queryStringParameters": None,
            "headers": headers or {}, "body": json.dumps(body) if body is not None else None}


class HandlerAuthTest(unittest.TestCase):
    def setUp(self):
        ssm = mock.Mock()
        ssm.get_parameter.side_effect = lambda Name, **kw: {"Parameter": {"Value": "tester@example.com"}}
        for p in (mock.patch.dict("os.environ", {"APP_PASSWORD_PARAM": "/test/pw", "SESSION_SECRET": "s3cret"}),
                  mock.patch.object(h, "password", return_value="pw"),
                  mock.patch.object(h, "engine", return_value=FakeEngine()),
                  mock.patch.object(h, "lemon", return_value=FakeLemon()),
                  mock.patch.object(auth, "_ssm", return_value=ssm),
                  mock.patch.object(auth, "_apple_keys", return_value=FakeKeys()),
                  mock.patch.object(auth, "_list_cache", (0.0, frozenset()))):
            p.start()
            self.addCleanup(p.stop)
        auth._secret.cache_clear()
        self.addCleanup(auth._secret.cache_clear)

    def sign_in(self, **kw):
        return h.handler(event("POST", "/api/auth/apple", {"identity_token": apple_token(**kw), "name": "Sam"}))

    def test_sign_in_then_use_the_api(self):
        r = self.sign_in()
        self.assertEqual(r["statusCode"], 200)
        token = json.loads(r["body"])["token"]
        bearer = {"Authorization": f"Bearer {token}"}
        me = h.handler(event("GET", "/api/me", headers=bearer))
        self.assertEqual(json.loads(me["body"]), {"email": "tester@example.com", "name": "Sam"})
        found = h.handler({**event("GET", "/api/vehicles", headers=bearer), "queryStringParameters": {"q": "test"}})
        self.assertEqual(found["statusCode"], 200)
        # <img> tags in the manual reader send the session as a cookie instead
        img = h.handler({**event("GET", "/api/vehicles"), "cookies": [f"app_session={token}"],
                         "queryStringParameters": {"q": "test"}})
        self.assertEqual(img["statusCode"], 200)

    def test_not_invited_is_403_with_the_email(self):
        r = self.sign_in(email="stranger@example.com", sub="001.x")
        self.assertEqual(r["statusCode"], 403)
        self.assertEqual(json.loads(r["body"])["email"], "stranger@example.com")

    def test_bad_apple_token_is_401(self):
        r = h.handler(event("POST", "/api/auth/apple", {"identity_token": apple_token(aud="com.other")}))
        self.assertEqual(r["statusCode"], 401)

    def test_bad_session_is_401_not_a_password_fallback(self):
        r = h.handler(event("GET", "/api/me", headers={"Authorization": "Bearer junk", "X-App-Password": "pw"}))
        self.assertEqual(r["statusCode"], 401)

    def test_web_password_still_works(self):
        r = h.handler({**event("GET", "/api/vehicles", headers={"X-App-Password": "pw"}),
                       "queryStringParameters": {"q": "test"}})
        self.assertEqual(r["statusCode"], 200)
        self.assertEqual(h.handler(event("GET", "/api/me", headers={"X-App-Password": "pw"}))["statusCode"], 401)


if __name__ == "__main__":
    unittest.main()
