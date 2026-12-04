import hashlib
import hmac
import secrets
from datetime import datetime, timedelta

from fastapi import HTTPException, Request

from core.database import get_db

_ITERATIONS = 310000


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), bytes.fromhex(salt), _ITERATIONS
    )
    return "pbkdf2_sha256$" + str(_ITERATIONS) + "$" + salt + "$" + digest.hex()


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        algorithm, iterations, salt, expected = stored_hash.split("$", 3)
        if algorithm != "pbkdf2_sha256":
            return False
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt), int(iterations)
        )
        return hmac.compare_digest(digest.hex(), expected)
    except (ValueError, TypeError):
        return False


def create_session(user_id: int) -> str:
    token = secrets.token_urlsafe(48)
    expires = (datetime.utcnow() + timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S")
    conn = get_db()
    conn.execute(
        "INSERT INTO sessions (token,user_id,expires_at) VALUES (?,?,?)",
        (token, user_id, expires),
    )
    conn.commit()
    conn.close()
    return token


def get_current_user(request: Request) -> dict | None:
    token = request.cookies.get("senna_session")
    if not token:
        return None

    conn = get_db()
    row = conn.execute(
        """SELECT u.id,u.username,u.role,u.theme,u.lang,u.allowed_modules,
                  u.must_change_password,u.created_at
           FROM sessions s JOIN users u ON u.id=s.user_id
           WHERE s.token=? AND s.expires_at>CURRENT_TIMESTAMP""",
        (token,),
    ).fetchone()
    if not row:
        conn.execute("DELETE FROM sessions WHERE token=?", (token,))
        conn.commit()
    conn.close()

    if not row:
        return None
    user = dict(row)
    user["must_change_password"] = bool(user.get("must_change_password", 0))
    return user


def require_user(request: Request) -> dict:
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return user


def require_active_user(request: Request) -> dict:
    user = require_user(request)
    if user.get("must_change_password"):
        raise HTTPException(status_code=403, detail="Password change required")
    return user


def require_admin(request: Request) -> dict:
    user = require_active_user(request)
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin required")
    return user
