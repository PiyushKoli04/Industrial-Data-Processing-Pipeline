"""Shared Flask extensions."""

from __future__ import annotations

from flask_limiter import Limiter
from flask_limiter.util import get_remote_address

# Rate limits are attached to routes in routes/auth.py and routes/profile.py.
# Storage defaults to in-memory (single worker); configure
# RATELIMIT_STORAGE_URI for multi-process deployments.
limiter = Limiter(key_func=get_remote_address)
