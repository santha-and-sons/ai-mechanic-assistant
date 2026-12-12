"""Sign in with Apple, for people you have approved.

The phone app shows Apple's sign-in sheet and sends the identity token Apple gives it to
POST /api/auth/apple. The token is checked against Apple's public keys (issuer, audience = the
app's bundle id, expiry). If the person's email (or Apple user id) is on the approved list, the
server answers with its own session token, which the app sends as `authorization: Bearer ...` on
every call. The list is read again every minute, so removing someone locks them out within a
minute, even on a phone that is already signed in.

Someone not on the list gets "not invited", and their sign-in is kept in the upload bucket under
auth/requests/ so you can see who asked and approve them:

    python -m mechanic_rag.auth list                  approved emails
    python -m mechanic_rag.auth requests              people who signed in but are not approved
    python -m mechanic_rag.auth allow someone@example.com
    python -m mechanic_rag.auth remove someone@example.com
    python -m mechanic_rag.auth allow '*'             anyone who signs in with Apple ('remove' it to go
                                                      back to the list; only people with the app can)

Approving "Hide My Email" users: their email is an @privaterelay.appleid.com address, which
`requests` shows; approve that address as it is.

Environment:
    ALLOWED_USERS_PARAM   SSM String parameter, approved emails / Apple user ids, one per line or
                          comma separated (default /mechanic/allowed-users). Missing or empty:
                          nobody gets in.
    ALLOWED_USERS         the list itself, instead of the parameter (local dev server only)
    SESSION_SECRET_PARAM  SSM SecureString, the key session tokens are signed with
                          (default /mechanic/session-secret). SESSION_SECRET overrides it (dev).
    APPLE_AUDIENCES       bundle ids the identity token may be issued to, comma separated.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import re
import time
from functools import lru_cache

APPLE_ISSUER = "https://appleid.apple.com"
APPLE_KEYS = "https://appleid.apple.com/auth/keys"
DEFAULT_AUDIENCES = "com.pradeepsanbuilds.mechanic,com.mechanicassistant.app"
SESSION_DAYS = 60
LIST_TTL = 60  # seconds the approved list is cached
REQUESTS = "auth/requests/"
ANYONE = "*"  # on the approved list: every Apple sign-in is let in


class AuthError(Exception):
    """Not signed in, or the sign-in could not be checked (HTTP 401)."""


class NotInvited(Exception):
    """Signed in, but not on the approved list (HTTP 403)."""

    def __init__(self, email: str):
        super().__init__(f"{email or 'This Apple ID'} is not approved yet.")
        self.email = email


# -- Apple identity tokens ---------------------------------------------------------------------

@lru_cache(maxsize=1)
def _apple_keys():
    import jwt

    return jwt.PyJWKClient(APPLE_KEYS, cache_keys=True, lifespan=24 * 3600, timeout=10)


def audiences() -> list[str]:
    return [a.strip() for a in os.environ.get("APPLE_AUDIENCES", DEFAULT_AUDIENCES).split(",") if a.strip()]


def verify_apple(identity_token: str, keys=None) -> dict:
    """The token's claims (sub, email, ...) if Apple issued it to this app and it has not expired."""
    import jwt

    if not identity_token or not isinstance(identity_token, str):
        raise AuthError("No Apple sign-in was sent.")
    try:
        key = (keys or _apple_keys()).get_signing_key_from_jwt(identity_token).key
        claims = jwt.decode(identity_token, key, algorithms=["RS256"], audience=audiences(), issuer=APPLE_ISSUER,
                            options={"require": ["sub", "exp", "iat"]}, leeway=60)
    except jwt.PyJWTError as e:
        raise AuthError(f"Apple sign-in could not be checked ({type(e).__name__}). Try again.") from e
    return claims


# -- the approved list --------------------------------------------------------------------------

_list_cache: tuple[float, frozenset[str]] = (0.0, frozenset())


def parse_list(text: str) -> frozenset[str]:
    return frozenset(x.strip().lower() for x in re.split(r"[,\s]+", text or "") if x.strip())


def _ssm():
    import boto3

    return boto3.client("ssm")


def list_param() -> str:
    return os.environ.get("ALLOWED_USERS_PARAM", "/mechanic/allowed-users")


def approved(fresh: bool = False) -> frozenset[str]:
    global _list_cache
    if os.environ.get("ALLOWED_USERS"):  # local dev server: the list in an environment variable
        return parse_list(os.environ["ALLOWED_USERS"])
    at, people = _list_cache
    if fresh or time.time() - at > LIST_TTL:
        try:
            people = parse_list(_ssm().get_parameter(Name=list_param())["Parameter"]["Value"])
        except Exception as e:  # missing parameter: nobody; unreadable: keep the last list a little longer
            if type(e).__name__ == "ParameterNotFound":
                people = frozenset()
            elif at:
                print(f"approved list unreadable, keeping the last one: {e}", flush=True)
            else:
                raise
        _list_cache = (time.time(), people)
    return people


def is_approved(sub: str, email: str) -> bool:
    people = approved()
    if ANYONE in people:  # `allow '*'`: anyone who signs in with Apple (only TestFlight testers have the app)
        return True
    return bool((email and email.lower() in people) or (sub and sub.lower() in people))


# -- session tokens -----------------------------------------------------------------------------

@lru_cache(maxsize=1)
def _secret() -> bytes:
    if os.environ.get("SESSION_SECRET"):
        return os.environ["SESSION_SECRET"].encode()
    name = os.environ.get("SESSION_SECRET_PARAM", "/mechanic/session-secret")
    return _ssm().get_parameter(Name=name, WithDecryption=True)["Parameter"]["Value"].encode()


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def make_session(sub: str, email: str, name: str = "", now: float | None = None) -> str:
    now = time.time() if now is None else now
    body = _b64(json.dumps({"sub": sub, "email": email, "name": name, "iat": int(now),
                            "exp": int(now + SESSION_DAYS * 86400)}, separators=(",", ":")).encode())
    sig = _b64(hmac.new(_secret(), body.encode(), hashlib.sha256).digest())
    return f"s1.{body}.{sig}"


def session_user(token: str, now: float | None = None) -> dict:
    """Who a session token belongs to, if it is genuine, unexpired and they are still approved."""
    try:
        v, body, sig = token.split(".")
        good = hmac.new(_secret(), body.encode(), hashlib.sha256).digest()
        if v != "s1" or not hmac.compare_digest(_unb64(sig), good):
            raise ValueError("signature")
        user = json.loads(_unb64(body))
    except Exception as e:
        raise AuthError("Please sign in again.") from e
    if user.get("exp", 0) < (time.time() if now is None else now):
        raise AuthError("Your sign-in has expired. Please sign in again.")
    if not is_approved(user.get("sub", ""), user.get("email", "")):
        raise NotInvited(user.get("email", ""))
    return user


# -- signing in ---------------------------------------------------------------------------------

def sign_in_apple(body: dict, store=None, keys=None) -> dict:
    """POST /api/auth/apple {identity_token, name?} -> {token, email, name}. Raises NotInvited
    (after noting the request in `store`) for someone not on the list."""
    if not isinstance(body, dict):
        raise AuthError("No Apple sign-in was sent.")
    claims = verify_apple(body.get("identity_token", ""), keys)
    sub, email = claims["sub"], str(claims.get("email") or "").lower()
    name = str(body.get("name") or "").strip()[:80]
    if not is_approved(sub, email):
        note_request(store, sub, email, name)
        raise NotInvited(email)
    return {"token": make_session(sub, email, name), "email": email, "name": name}


def note_request(store, sub: str, email: str, name: str) -> None:
    print(f"sign-in not approved: {email or sub}", flush=True)
    if store is None:
        return
    key = f"{REQUESTS}{hashlib.sha256(sub.encode()).hexdigest()[:24]}.json"
    try:
        rec = store.get_json(key) or {"sub": sub, "first": int(time.time()), "count": 0}
        rec.update(email=email or rec.get("email", ""), name=name or rec.get("name", ""), last=int(time.time()),
                   count=rec.get("count", 0) + 1)
        store.put_json(key, rec)
    except Exception as e:  # the "not invited" answer matters more than the note
        print(f"could not note the sign-in request: {e}", flush=True)


# -- command line -------------------------------------------------------------------------------

def _save_list(people: set[str]) -> None:
    _ssm().put_parameter(Name=list_param(), Value="\n".join(sorted(people)) or " ", Type="String", Overwrite=True)


def main(argv=None) -> None:
    p = argparse.ArgumentParser(prog="python -m mechanic_rag.auth", description="Who may sign in to the app.")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="approved emails")
    r = sub.add_parser("requests", help="sign-ins that are not approved")
    r.add_argument("--bucket", default=os.environ.get("UPLOAD_BUCKET", ""))
    for c in ("allow", "remove"):
        sub.add_parser(c).add_argument("who", nargs="+", help="email address or Apple user id")
    a = p.parse_args(argv)
    if a.cmd == "list":
        print("\n".join(sorted(approved(fresh=True))) or "(nobody yet)")
    elif a.cmd in ("allow", "remove"):
        people = set(approved(fresh=True))
        who = {w.strip().lower() for w in a.who}
        people = people | who if a.cmd == "allow" else people - who
        _save_list(people)
        print(f"{'Approved' if a.cmd == 'allow' else 'Removed'}: {', '.join(sorted(who))}. "
              f"{len(people)} approved in all; takes effect within a minute.")
    elif a.cmd == "requests":
        import boto3

        if not a.bucket:
            p.error("--bucket (or UPLOAD_BUCKET) is needed")
        s3 = boto3.client("s3")
        people = approved(fresh=True)
        rows = []
        for page in s3.get_paginator("list_objects_v2").paginate(Bucket=a.bucket, Prefix=REQUESTS):
            for o in page.get("Contents", []):
                rec = json.loads(s3.get_object(Bucket=a.bucket, Key=o["Key"])["Body"].read())
                if rec.get("email", "").lower() not in people and rec.get("sub", "").lower() not in people:
                    rows.append(rec)
        for rec in sorted(rows, key=lambda x: -x.get("last", 0)):
            when = time.strftime("%d %b %H:%M", time.localtime(rec.get("last", 0)))
            print(f"{when}  {rec.get('email') or '(no email)':40} {rec.get('name', ''):20} x{rec.get('count', 1)}"
                  f"  id {rec['sub']}")
        if not rows:
            print("No sign-ins waiting.")


if __name__ == "__main__":
    main()
