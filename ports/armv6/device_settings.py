"""Display and collection preferences shared by all three Pi services."""
import fcntl
import json
import os
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

if __package__:
    from . import panel_feed
    from .provider_catalog import UPSTREAM_CATALOG
    from .receive import atomic_write
else:
    import panel_feed
    from provider_catalog import UPSTREAM_CATALOG
    from receive import atomic_write

DEFAULTS = {"timezone": "Asia/Taipei", "language": "zh-Hant", "interval": 5}
INTERVALS = (1, 3, 5, 10, 15, 30, 60)
FILENAME = "device-settings.json"
DEFAULT_PANEL_ROWS = ("codex", "antigravity", "deepseek")
PANEL_NAMES = {**UPSTREAM_CATALOG, "antigravity": "Gemini / Antigravity"}


def validated_panel_rows(rows):
    if (not isinstance(rows, (list, tuple)) or not 1 <= len(rows) <= len(PANEL_NAMES)
            or not all(isinstance(key, str) and key in PANEL_NAMES for key in rows)
            or len(set(rows)) != len(rows)):
        raise ValueError("請選擇至少一個服務商，並確認服務商有效且沒有重複")
    return list(rows)


def panel_pages(rows):
    selected = validated_panel_rows(rows)
    count = (len(selected) + 2) // 3
    size, larger = divmod(len(selected), count)
    pages = []
    start = 0
    for page in range(count):
        end = start + size + (1 if page < larger else 0)
        pages.append(selected[start:end])
        start = end
    return pages


def validated(timezone, language, interval, panel_rows=None):
    if (not isinstance(timezone, str) or not timezone or len(timezone) > 128
            or timezone in ("localtime", "posixrules") or timezone.startswith(("right/", "posix/"))):
        raise ValueError("無效的時區")
    try:
        ZoneInfo(timezone)
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise ValueError("無效的時區") from exc
    if language not in ("zh-Hant", "en") or type(interval) is not int or interval not in INTERVALS:
        raise ValueError("無效的語言或更新頻率")
    out = {"timezone": timezone, "language": language, "interval": interval}
    if panel_rows is not None:
        out["panel_rows"] = validated_panel_rows(panel_rows)
    return out


def load(home):
    try:
        with (Path(home) / FILENAME).open("rb") as f:
            return validated(**json.loads(f.read(2048)))
    except (FileNotFoundError, ValueError, TypeError, RecursionError):
        return DEFAULTS.copy()


def _update(home, changes):
    home = Path(home)
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory = os.open(home, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        settings = validated(**{**load(home), **changes})
        atomic_write(home / FILENAME, json.dumps(settings).encode())
        panel_feed.publish_settings(home)
        os.fsync(directory)
    finally:
        os.close(directory)
    return settings


def save(home, timezone, language, interval):
    return _update(home, validated(timezone, language, interval))


def save_panel_rows(home, rows):
    return _update(home, {"panel_rows": validated_panel_rows(rows)})


def stale_after(interval):
    return 3 * interval * 60
