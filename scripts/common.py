"""Runtime configuration; Python standard library only."""

import logging
import os
from dataclasses import dataclass
from datetime import time
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULTS_FILE = Path(__file__).resolve().parents[1] / "config" / "defaults.env"
DEFAULTS = dict(
    line.split("=", 1)
    for line in DEFAULTS_FILE.read_text().splitlines()
    if line and not line.startswith("#")
)
DEFAULT_URLS = tuple(DEFAULTS[f"DEFAULT_DOWNLOAD_URL_{i}"] for i in range(1, 5))


def setup_logging():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S %Z",
    )


def integer(name: str, default: int, minimum: int = 1) -> int:
    value = int(os.environ.get(name, str(default)))
    if value < minimum:
        raise ValueError(f"{name} must be >= {minimum}")
    return value


@dataclass(frozen=True)
class Config:
    data_dir: Path
    sing_box: str
    urls: tuple
    budget: int
    connect_timeout: int
    request_timeout: int
    curl_retries: int
    validation_timeout: int
    retry_delays: tuple
    timezone: ZoneInfo
    update_time: time
    state_dir: Path = Path("/state")

    @property
    def rules(self):
        return self.data_dir / "adblocksingbox.srs"

    @classmethod
    def load(cls):
        schedule = os.environ.get("UPDATE_TIME", "04:30")
        parts = schedule.split(":")
        if len(parts) != 2 or any(len(p) != 2 or not p.isdigit() for p in parts):
            raise ValueError("UPDATE_TIME must be HH:MM")
        update_time = time(int(parts[0]), int(parts[1]))
        delays = tuple(
            int(n) for n in os.environ.get("RETRY_DELAYS_SECONDS", "30,60,120,300,1800").split(",")
        )
        if not delays or any(n < 1 for n in delays):
            raise ValueError("RETRY_DELAYS_SECONDS must contain positive integers")
        urls = tuple(
            os.environ.get(f"DOWNLOAD_URL_{i}", url) for i, url in enumerate(DEFAULT_URLS, 1)
        )
        urls = tuple(url for url in urls if url)
        if not urls:
            raise ValueError(
                "Configure at least one DOWNLOAD_URL_1 through DOWNLOAD_URL_4 "
                "before starting the updater"
            )
        try:
            timezone = ZoneInfo(os.environ.get("TZ", "UTC"))
        except ZoneInfoNotFoundError as error:
            raise ValueError("TZ must be an installed IANA timezone") from error
        return cls(
            Path(os.environ.get("DATA_DIR", "/data")),
            os.environ.get("SING_BOX_BINARY", "/usr/local/bin/sing-box"),
            urls,
            integer("UPDATE_BUDGET_SECONDS", 180),
            integer("CONNECT_TIMEOUT_SECONDS", 10),
            integer("REQUEST_TIMEOUT_SECONDS", 45),
            integer("CURL_RETRIES", 2, 0),
            integer("VALIDATION_TIMEOUT_SECONDS", 15),
            delays,
            timezone,
            update_time,
            Path(os.environ.get("STATE_DIR", "/state")),
        )
