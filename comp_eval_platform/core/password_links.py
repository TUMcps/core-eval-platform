"""One-time "set a new password" links.

``manage.py reset_user_passwords`` makes them, and ``POST /api/auth/password-reset/confirm/``
accepts them. A link carries the user's id and a token from Django's password-reset token
generator. The token is bound to the user's current password hash, so it stops working as
soon as the password changes (one use), and to ``SECRET_KEY``, so links made before a key
change do not work. It expires after ``PASSWORD_RESET_TIMEOUT``.
"""
import uuid
from typing import Optional

from django.contrib.auth.tokens import default_token_generator
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode

from .models import User


def make_link(user: User, base_url: str) -> str:
    """The frontend page where ``user`` chooses a new password."""
    uid = urlsafe_base64_encode(force_bytes(str(user.pk)))
    token = default_token_generator.make_token(user)
    return f"{base_url.rstrip('/')}/reset-password/{uid}/{token}"


def user_from_link(uid, token) -> Optional[User]:
    """The user a link belongs to, or ``None`` if the id, the token or its age is wrong."""
    if not isinstance(uid, str) or not isinstance(token, str):
        return None
    try:
        user = User.objects.get(pk=uuid.UUID(force_str(urlsafe_base64_decode(uid))))
    except (ValueError, OverflowError, User.DoesNotExist):
        return None
    return user if default_token_generator.check_token(user, token) else None
