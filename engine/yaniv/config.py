"""Settings from environment variables. See `.env.example`."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


@dataclass(frozen=True)
class Config:
    data_dir: Path = field(default_factory=lambda: Path(_env("DATA_DIR", "data")))
    database_url: str = field(default_factory=lambda: _env("DATABASE_URL"), repr=False)
    # Interface
    ui_origin: str = field(default_factory=lambda: _env("UI_ORIGIN", "http://localhost:3000"))
    session_secret: str = field(default_factory=lambda: _env("SESSION_SECRET"), repr=False)
    setup_code: str = field(default_factory=lambda: _env("SETUP_CODE"), repr=False)
    recovery_code: str = field(default_factory=lambda: _env("RECOVERY_CODE"), repr=False)
    no_login: bool = field(default_factory=lambda: _env("LOCAL_NO_LOGIN") == "1")
    auto_stop: bool = field(default_factory=lambda: _env("AUTO_STOP") == "1")
    # Broker
    tasty_secret: str = field(default_factory=lambda: _env("TASTY_CLIENT_SECRET"), repr=False)
    tasty_refresh: str = field(default_factory=lambda: _env("TASTY_REFRESH_TOKEN"), repr=False)
    tasty_account: str = field(default_factory=lambda: _env("TASTY_ACCOUNT"), repr=False)
    # Past prices
    alpaca_key: str = field(default_factory=lambda: _env("ALPACA_KEY_ID"), repr=False)
    alpaca_secret: str = field(default_factory=lambda: _env("ALPACA_SECRET_KEY"), repr=False)
    # File storage
    r2_endpoint: str = field(default_factory=lambda: _env("R2_ENDPOINT"))
    r2_bucket: str = field(default_factory=lambda: _env("R2_BUCKET"))
    r2_key: str = field(default_factory=lambda: _env("R2_ACCESS_KEY_ID"), repr=False)
    r2_secret: str = field(default_factory=lambda: _env("R2_SECRET_ACCESS_KEY"), repr=False)
    # Other
    sec_user_agent: str = field(default_factory=lambda: _env("SEC_USER_AGENT"), repr=False)
    telegram_token: str = field(default_factory=lambda: _env("TELEGRAM_BOT_TOKEN"), repr=False)
    telegram_chat: str = field(default_factory=lambda: _env("TELEGRAM_CHAT_ID"), repr=False)

    @property
    def db_url(self) -> str:
        return self.database_url or f"sqlite:///{self.data_dir / 'engine.db'}"

    @property
    def has_broker(self) -> bool:
        return bool(self.tasty_secret and self.tasty_refresh and self.tasty_account)

    @property
    def has_alpaca(self) -> bool:
        return bool(self.alpaca_key and self.alpaca_secret)

    def connections(self) -> dict[str, bool]:
        """Which outside services are set up. Never the values."""
        return {"tastytrade": self.has_broker, "alpaca": self.has_alpaca, "r2": bool(self.r2_endpoint and self.r2_bucket),
                "telegram": bool(self.telegram_token and self.telegram_chat), "sec": bool(self.sec_user_agent),
                "postgres": self.database_url.startswith("postgres")}


def load_dotenv(path: Path) -> None:
    """Read KEY=VALUE lines into the environment without overriding what is already set."""
    if path.exists():
        for line in path.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, _, v = line.partition("=")
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


