import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def _parse_int_set(raw: str) -> set[int]:
    result: set[int] = set()
    for part in raw.split(","):
        item = part.strip()
        if not item:
            continue
        try:
            result.add(int(item))
        except ValueError:
            raise ValueError(f"Invalid numeric ID in ADMIN_IDS: {item!r}")
    return result


def _parse_channel_set(raw: str) -> set[str]:
    result: set[str] = set()
    for part in raw.split(","):
        item = part.strip()
        if not item:
            continue
        if item.startswith("https://t.me/"):
            item = "@" + item.removeprefix("https://t.me/").split("/")[0].lstrip("@")
        result.add(item.lower())
    return result


BOT_TOKEN: str = os.getenv("BOT_TOKEN", "").strip()
ADMIN_IDS: set[int] = _parse_int_set(os.getenv("ADMIN_IDS", ""))
ALLOWED_CHANNELS: set[str] = _parse_channel_set(os.getenv("ALLOWED_CHANNELS", ""))
NOTIFY_ADMINS: bool = os.getenv("NOTIFY_ADMINS", "true").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}

_raw_db_path = os.getenv("DB_PATH", "data/lectures.db").strip() or "data/lectures.db"
DB_PATH: Path = Path(_raw_db_path)
if not DB_PATH.is_absolute():
    DB_PATH = BASE_DIR / DB_PATH


def validate_config() -> None:
    if not BOT_TOKEN or BOT_TOKEN == "YOUR_BOT_TOKEN_HERE":
        raise RuntimeError(
            "BOT_TOKEN is missing! Copy .env.example to .env and paste your token from @BotFather."
        )
