"""Remote processing service package (FastAPI)."""

from .app import SERVICE_VERSION, create_remote_app
from .settings import RemoteSettings
from .storage import RemoteStore

__all__ = ["SERVICE_VERSION", "RemoteSettings", "RemoteStore", "create_remote_app"]
