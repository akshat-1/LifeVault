"""Runtime configuration, OS data paths and environment self-checks."""

from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import platformdirs

MiB = 1024 * 1024
MIN_SQLITE = (3, 35, 0)  # UPSERT ... WHERE and row-value comparisons


def _resolve_tz(name: str | None) -> ZoneInfo:
    if name:
        return ZoneInfo(name)
    try:
        import tzlocal

        return ZoneInfo(tzlocal.get_localzone_name())
    except (ZoneInfoNotFoundError, ImportError, ValueError, TypeError):
        return ZoneInfo("UTC")


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    host: str = "127.0.0.1"
    port: int = 8765
    attachment_limit_bytes: int = 25 * MiB
    db_warn_bytes: int = 150 * MiB
    idle_lock_minutes: int = 15
    persist_debounce_s: float = 0.5
    persist_max_delay_s: float = 2.0
    sync_debounce_s: float = 4.0
    tombstone_retention_days: int = 90
    sync_poll_s: float = 60.0
    import_limit_bytes: int = 2048 * MiB
    desktop_notifications: bool = False
    allow_remote: bool = False
    # Extra browser origins allowed to call the API (e.g. the Vite dev server).
    dev_origins: tuple[str, ...] = ()
    static_dir: Path | None = None
    user_tz: ZoneInfo = field(default_factory=lambda: ZoneInfo("UTC"))

    @property
    def mirror_path(self) -> Path:
        return self.data_dir / "vault.pvault"

    @property
    def rollback_dir(self) -> Path:
        return self.data_dir / "rollbacks"

    @property
    def tmp_dir(self) -> Path:
        return self.data_dir / "tmp"


LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


def _static_dir(value: str | None) -> Path | None:
    if value:
        return Path(value)
    built = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    return built if built.is_dir() else None


def load_settings(**overrides: object) -> Settings:
    env = os.environ
    data_dir = Path(
        env.get("LIFEVAULT_DATA_DIR") or platformdirs.user_data_dir("lifevault", appauthor=False)
    )
    values: dict[str, object] = {
        "data_dir": data_dir,
        "host": env.get("LIFEVAULT_HOST", "127.0.0.1"),
        "port": int(env.get("LIFEVAULT_PORT", "8765")),
        "attachment_limit_bytes": int(env.get("LIFEVAULT_ATTACHMENT_LIMIT_MB", "25")) * MiB,
        "user_tz": _resolve_tz(env.get("LIFEVAULT_TZ")),
        "dev_origins": tuple(o for o in env.get("LIFEVAULT_DEV_ORIGINS", "").split(",") if o),
        "desktop_notifications": env.get("LIFEVAULT_NOTIFY", "") == "1",
        "static_dir": _static_dir(env.get("LIFEVAULT_STATIC_DIR")),
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


class EnvironmentCheckError(RuntimeError):
    pass


def self_check() -> None:
    """Fail fast on Python/SQLite builds missing features LifeVault depends on."""
    if sqlite3.sqlite_version_info < MIN_SQLITE:
        raise EnvironmentCheckError(
            f"SQLite {sqlite3.sqlite_version} is too old; need >= {'.'.join(map(str, MIN_SQLITE))}"
        )
    if not hasattr(sqlite3.Connection, "deserialize"):
        raise EnvironmentCheckError(
            "sqlite3.Connection.deserialize is unavailable (needs Python >= 3.11 with a SQLite "
            "build that supports serialization)"
        )
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("CREATE VIRTUAL TABLE _fts_probe USING fts5(x)")
    except sqlite3.OperationalError as exc:
        raise EnvironmentCheckError("SQLite was built without FTS5") from exc
    finally:
        conn.close()
