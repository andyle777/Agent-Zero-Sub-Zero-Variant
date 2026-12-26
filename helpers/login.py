from helpers import dotenv
import hashlib
import hmac


def get_credentials_hash():
    user = dotenv.get_dotenv_value(dotenv.KEY_AUTH_LOGIN)
    password = dotenv.get_dotenv_value(dotenv.KEY_AUTH_PASSWORD)
    if not user:
        return None
    return hashlib.sha256(f"{user}:{password}".encode()).hexdigest()


def get_session_auth_value(secret: str | None) -> str | None:
    """Value stored in the session cookie to prove authentication.

    This is an HMAC of the credentials hash keyed by the application
    secret, never the credentials hash itself: Flask session cookies are
    signed, not encrypted, so a stored credentials hash would be readable
    by anyone holding the cookie and directly offline-crackable (#2138).
    Returns None when no credentials are configured (login disabled) or
    no secret is available.
    """
    credentials_hash = get_credentials_hash()
    if not credentials_hash or not secret:
        return None
    return hmac.new(
        secret.encode(), credentials_hash.encode(), hashlib.sha256
    ).hexdigest()


def is_login_required():
    user = dotenv.get_dotenv_value(dotenv.KEY_AUTH_LOGIN)
    return bool(user)
