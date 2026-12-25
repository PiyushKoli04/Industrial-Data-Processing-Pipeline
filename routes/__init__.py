from .api import bp as api_bp
from .auth import bp as auth_bp
from .pages import bp as pages_bp
from .profile import bp as profile_bp

__all__ = ["api_bp", "auth_bp", "pages_bp", "profile_bp"]
