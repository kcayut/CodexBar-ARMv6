"""Raspberry Pi Zero 的 250 × 122 黑白電子紙用量顯示器。"""
import argparse
import hashlib
import importlib
import io
import json
import os
from datetime import datetime
from functools import lru_cache
from itertools import groupby
from pathlib import Path
import signal
import re
import socket
import ssl
import time
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw, ImageFont
if __package__:
    from . import device_settings
    from .provider_catalog import panel_source
    from .receive import LIMIT, SUMMARY, boot_id, decode, reference_time
else:
    import device_settings
    from provider_catalog import panel_source
    from receive import LIMIT, SUMMARY, boot_id, decode, reference_time

SIZE = (250, 122)
DRIVERS = {
    "bw-v1": "epd2in13",
    "bw-v2": "epd2in13_V2",
    "bw-v3": "epd2in13_V3",
    "bw-v4": "epd2in13_V4",
}
SOURCES = {"cli": "CLI", "antigravity": "Antigravity", "api": "API"}
TEXT = {
    "zh-Hant": {
        "remaining": "剩餘用量", "usage": "AI 用量", "now": "現在", "last": "最後更新", "stale": "過期", "web": "網頁",
        "manual": "手動", "auto": "自動",
        "no_data": "尚無資料", "unavailable": "暫時無法取得", "overflow": "額度明細請見管理頁",
        "setup": "首次設定 · 用瀏覽器開啟", "code": "配對碼", "until": "有效至", "pin": "憑證 SHA-256 開頭",
    },
    "en": {
        "remaining": "Remaining", "usage": "AI usage", "now": "Now", "last": "Last updated", "stale": "Stale", "web": "Web",
        "manual": "Manual", "auto": "Auto",
        "no_data": "No data", "unavailable": "Unavailable", "overflow": "See details on the web",
        "setup": "Setup · Open in browser", "code": "Code", "until": "Until", "pin": "Cert SHA-256 prefix",
    },
}
MIN_FULL_INTERVAL = 180
MAX_PARTIALS = 5
DAILY_FULL = 24 * 60 * 60


def read_snapshot(path, *, strict=False):
    # The sender replaces the finished summary atomically.
    with path.open("rb") as stream:
        data = stream.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError("摘要過大")
    doc = decode(data) if strict else json.loads(data)
    if not isinstance(doc, dict) or doc.get("version") != 1 or not isinstance(doc.get("services"), list):
        raise ValueError("不支援的摘要")
    return doc, hashlib.sha256(data).hexdigest()


def read_summary(path):
    return read_snapshot(path)[0]


def receipt_time(path, summary, digest, current_boot, now):
    try:
        receipt = json.loads(path.with_suffix(".clock.json").read_bytes())
    except (OSError, ValueError, RecursionError):
        receipt = None
    return reference_time(receipt, digest, summary.get("updated_at"), current_boot, now)


def metric_text(service):
    metrics = service.get("metrics")
    if not isinstance(metrics, list):
        return ""
    parts = []
    for item in metrics:
        if not isinstance(item, dict):
            continue
        label, value = item.get("label"), item.get("value")
        if not all(isinstance(s, str) and s.isascii() and s.isprintable() and len(s) <= 32 for s in (label, value)):
            continue
        parts.append(f"{label} {value}")
    return "    ".join(parts)


def zone_label(settings):
    zone = settings["timezone"]
    if zone == "Asia/Taipei" and settings["language"] == "zh-Hant":
        return "台北時間"
    if zone.startswith("Etc/"):
        return zone
    return zone.rsplit("/", 1)[-1].replace("_", " ")


def rows(summary, now, settings=device_settings.DEFAULTS):
    text = TEXT[settings["language"]]
    sources = {**SOURCES, "web": text["web"]}
    zone = ZoneInfo(settings["timezone"])
    stale_after = device_settings.stale_after(settings["interval"])
    by_id = {s["id"]: s for s in summary.get("services", [])
             if isinstance(s, dict) and isinstance(s.get("id"), str)}
    for provider in settings.get("panel_rows", device_settings.DEFAULT_PANEL_ROWS):
        key = panel_source(provider)[0]
        name = device_settings.PANEL_NAMES[provider]
        service = by_id.get(key, {})
        source = service.get("source")
        metrics = metric_text(service)
        if key == "claude":
            # A valid automatic snapshot can contain only "--" placeholders.
            if source == "auto" and "%" not in metrics:
                metrics = ""
            if source in ("auto", "manual"):
                name += " · " + text[source]
        source = sources.get(source) if isinstance(source, str) else None
        if source and key == "gemini":
            name = "Gemini / " + source
        last = service.get("last_success")
        if type(last) is not int or not 0 < last <= 253402214399 or not metrics:
            yield name, text["no_data"], text["unavailable"]
            continue
        stamp = datetime.fromtimestamp(last, zone).strftime("%m/%d %H:%M")
        if service.get("status") != "ok" or not -60 <= now - last < stale_after:
            stamp = text["stale"] + "  " + stamp
        yield name, stamp, metrics


@lru_cache()
def font(size):
    for path in ("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
                 "/System/Library/Fonts/STHeiti Medium.ttc"):
        if Path(path).is_file():
            return ImageFont.truetype(path, size)
    raise RuntimeError("需要 fonts-wqy-microhei 字型以顯示繁體中文")


def header(draw, title, settings, timestamp, show_clock=False, last_in_header=True, page_label=""):
    draw.rectangle((0, 0, 249, 16), fill=0)
    draw.text((5, 2), title, font=font(13), anchor="lt", fill=1)
    left = draw.textbbox((5, 2), title, font=font(13), anchor="lt")[2] + 5
    right = 245
    local = datetime.fromtimestamp(timestamp, ZoneInfo(settings["timezone"]))
    prefix = ""
    if show_clock:
        text = TEXT[settings["language"]]
        if last_in_header:
            draw.text((245, 3), text["last"], font=font(11), anchor="rt", fill=1)
            right = draw.textbbox((245, 3), text["last"], font=font(11), anchor="rt")[0] - 5
        prefix = f'{text["now"]} {local:%H:%M} '
    suffix = "  " + page_label if page_label else ""
    label = prefix + zone_label(settings) + suffix
    if draw.textlength(label, font=font(11)) > right - left:
        offset = local.strftime("%z")
        label = prefix + ("" if show_clock else "UTC") + f"{offset[:3]}:{offset[3:5]}" + suffix
        if page_label and draw.textlength(label, font=font(11)) > right - left:
            label = prefix + page_label
    x, anchor = ((left + right) // 2, "mt") if show_clock and last_in_header else (right, "rt")
    draw.text((x, 3), label, font=font(11), anchor=anchor, fill=1)


@lru_cache(maxsize=256)
def fitted_size(label, width, largest, smallest):
    for size in range(largest, smallest - 1, -1):
        if font(size).getbbox(label, anchor="lt")[2] <= width:
            return size
    return 0


def provider_name(draw, name, y, size, width):
    if not fitted_size(name, width, size, size):
        while name and not fitted_size(name + "…", width, size, size):
            name = name[:-1]
        name += "…"
    draw.text((5, y), name, font=font(size), anchor="lt", fill=0)


def wide_metrics(draw, fields, count, y, text):
    lines = [label + " " + value for label, _, value in fields]
    if count == 1 and len(lines) <= 3:
        spacing = 54 // len(lines)
        for index, line in enumerate(lines):
            size = fitted_size(line, 240, min(spacing - 2, 25), 11)
            draw.text((5, y + spacing * index), line if size else text["overflow"],
                      font=font(size or 12), anchor="lt", fill=0)
        return
    for visible in range(len(lines), 0, -1):
        line = "    ".join(lines[:visible]) + ("  …" if visible < len(lines) else "")
        size = fitted_size(line, 240, 21 if count == 2 else 17, 11)
        if size:
            draw.text((5, y), line, font=font(size), anchor="lt", fill=0)
            return
    draw.text((5, y), text["overflow"], font=font(12), anchor="lt", fill=0)


def draw_metrics(draw, metric, count, y, text):
    # A single provider has space for stacked labels. Lists keep each label beside its value.
    value_size = {1: 39, 2: 26, 3: 17}[count]
    label_size = {1: 14, 2: 13, 3: 11}[count]
    if metric == text["unavailable"]:
        draw.text((5, y + (6 if count == 1 else 0)), metric,
                  font=font({1: 25, 2: 20, 3: 15}[count]), anchor="lt", fill=0)
        return
    fields = [field.rpartition(" ") for field in metric.split("    ")]
    cell = 240 // len(fields)
    sizes = []
    for label, _, value in fields:
        if not label or not value:
            draw.text((5, y), text["overflow"], font=font(12), anchor="lt", fill=0)
            return
        label_width = font(label_size).getbbox(label, anchor="lt")[2]
        room = cell - 4
        size = fitted_size(value, room if count == 1 else room - label_width - 4, value_size, 12)
        if not size or label_width > room:
            wide_metrics(draw, fields, count, y, text)
            return
        sizes.append((size, label_width))
    for i, ((label, _, value), (size, label_width)) in enumerate(zip(fields, sizes)):
        x = 5 + i * cell
        if count == 1:
            draw.text((x, y), label, font=font(label_size), anchor="lt", fill=0)
            draw.text((x, y + 49), value, font=font(size), anchor="ls", fill=0)
        else:
            baseline = y + value_size - 4
            draw.text((x, baseline), label, font=font(label_size), anchor="ls", fill=0)
            draw.text((x + label_width + 4, baseline), value, font=font(size), anchor="ls", fill=0)


def render(summary, now, settings=device_settings.DEFAULTS, displayed_at=None, page=0):
    text = TEXT[settings["language"]]
    image = Image.new("1", SIZE, 1)
    draw = ImageDraw.Draw(image)
    pages = device_settings.panel_pages(settings.get("panel_rows", device_settings.DEFAULT_PANEL_ROWS))
    if type(page) is not int or not 0 <= page < len(pages):
        raise ValueError("電子紙頁碼超出範圍")
    selected = pages[page]
    title = "remaining" if set(selected) <= {"codex", "antigravity", "deepseek", "claude"} else "usage"
    entries = list(rows(summary, now, {**settings, "panel_rows": selected}))
    count = len(entries)
    header(draw, text[title], settings, displayed_at if displayed_at is not None else time.time(),
           show_clock=True, last_in_header=count > 1,
           page_label=f"{page + 1}/{len(pages)}" if len(pages) > 1 else "")
    if count == 1:
        name, stamp, metric = entries[0]
        provider_name(draw, name, 22, 18, 240)
        draw_metrics(draw, metric, count, 47, text)
        draw.line((5, 103, 244, 103), fill=0)
        draw.text((5, 107), text["last"], font=font(12), anchor="lt", fill=0)
        draw.text((245, 107), stamp, font=font(12), anchor="rt", fill=0)
        return image
    spacing = (SIZE[1] - 17) // count
    title_size = 15 if count == 2 else 13
    for index, (name, stamp, metric) in enumerate(entries):
        top = (21 if count == 2 else 18) + spacing * index
        provider_name(draw, name, top, title_size, 235 - draw.textlength(stamp, font=font(12)))
        draw.text((245, top), stamp, font=font(12), anchor="rt", fill=0)
        draw_metrics(draw, metric, count, top + title_size + (4 if count == 2 else 2), text)
        if index < count - 1:
            divider = 16 + spacing * (index + 1)
            draw.line((5, divider, 244, divider), fill=0)
    return image


def preview_png(home, rows=None, page=0):
    """Render at preview time without opening the panel or showing its private pairing card."""
    home = Path(home)
    settings = device_settings.load(home)
    if rows is not None:
        settings["panel_rows"] = device_settings.validated_panel_rows(rows)
    feed = home / "panel"
    path = (feed if feed.is_dir() else home) / "summary.json"
    try:
        summary, digest = read_snapshot(path, strict=True)
    except (OSError, ValueError, RecursionError):
        summary, digest = {}, None
    now = receipt_time(path, summary, digest, boot_id(), time.monotonic())
    buf = io.BytesIO()
    render(summary, now, settings, page=page).save(buf, format="PNG")
    return buf.getvalue()


def draw_address(draw, address):
    if draw.textlength(address, font=font(14)) <= 240:
        draw.text((5, 21), address, font=font(14), anchor="lt", fill=0)
        return
    # The address can include a 63-character DNS label. Wrap it above the code.
    for size, height, top in ((11, 13, 19), (9, 10, 17)):
        lines = [""]
        for char in address:
            if draw.textlength(lines[-1] + char, font=font(size)) > 240:
                lines.append("")
            lines[-1] += char
        if top + len(lines) * height <= 47:
            for i, line in enumerate(lines):
                draw.text((5, top + i * height), line, font=font(size), anchor="lt", fill=0)
            return


def pairing_image(home, settings=device_settings.DEFAULTS):
    if (home / "admin-password.json").exists():
        return None
    try:
        pair = json.loads((home / "pair-display.json").read_bytes())
        code = pair["code"]
        if not re.fullmatch(r"[0-9]{8}", code) or not time.time() < pair["expires"] <= time.time() + 610:
            return None
        if "fingerprint" in pair:
            fingerprint = pair["fingerprint"]
            if not isinstance(fingerprint, str) or not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
                return None
        else:
            cert = ssl.PEM_cert_to_DER_cert((home / "tls.crt").read_text())
            fingerprint = hashlib.sha256(cert).hexdigest()
    except (OSError, ValueError, KeyError, TypeError):
        return None
    pin = fingerprint[:32].upper()
    text = TEXT[settings["language"]]
    image = Image.new("1", SIZE, 1)
    draw = ImageDraw.Draw(image)
    header(draw, text["setup"], settings, pair["expires"])
    hostname = socket.gethostname().split(".")[0]
    draw_address(draw, f"https://{hostname}.local:8443")
    draw.text((5, 48), text["code"], font=font(16), anchor="lt", fill=0)
    draw.text((70, 47), code[:4] + " " + code[4:], font=font(28), anchor="lt", fill=0)
    expiry = datetime.fromtimestamp(pair["expires"], ZoneInfo(settings["timezone"])).strftime("%m/%d %H:%M")
    draw.text((5, 77), f'{text["until"]} {expiry} · {text["pin"]}', font=font(12), anchor="lt", fill=0)
    for start, top in ((0, 93), (16, 107)):
        groups = (pin[i:i+4] for i in range(start, start + 16, 4))
        draw.text((5, top), " ".join(groups), font=font(12), anchor="lt", fill=0)
    return image


def partial_v4(panel, previous, current):
    # Deep sleep cuts panel power. Restore both RAM planes before driving any pixels.
    for plane in (0x26, 0x24):
        panel.SetCursor(0, 0)
        panel.send_command(plane)
        panel.send_data2(previous)
    panel.send_command(0x3C)  # Keep the border idle during a differential update.
    panel.send_data(0x80)

    # getbuffer() already rotated the landscape frame. A RAM column is eight pixels wide.
    stride = (panel.width + 7) // 8
    for column in range(stride):
        old = previous[column::stride]
        new = current[column::stride]
        if old == new:
            continue
        for changed, rows in groupby(range(panel.height), key=lambda y: old[y] != new[y]):
            if changed:
                run = list(rows)
                start, end = run[0], run[-1]
                x = column * 8
                panel.SetWindow(x, start, min(x + 7, panel.width - 1), end)
                panel.SetCursor(column, start)  # The driver's cursor takes a byte address.
                panel.send_command(0x24)
                panel.send_data2(new[start:end + 1])
    panel.SetWindow(0, 0, panel.width - 1, panel.height - 1)
    panel.SetCursor(0, 0)
    panel.TurnOnDisplayPart()  # One differential waveform for all changed regions.


def refresh(model, image, previous=None):
    driver = importlib.import_module("waveshare_epd." + DRIVERS[model])
    panel = driver.EPD()
    if image.size != (panel.height, panel.width):
        raise ValueError("面板尺寸不符")
    if model == "bw-v1":
        result = panel.init(panel.lut_full_update)
    elif model == "bw-v2":
        result = panel.init(panel.FULL_UPDATE)
    else:
        result = panel.init()
    if result not in (0, None):
        raise OSError("電子紙初始化失敗")
    try:
        current = panel.getbuffer(image)
        if model != "bw-v4":
            panel.display(current)
        elif previous is None:
            panel.displayPartBaseImage(current)
        else:
            partial_v4(panel, panel.getbuffer(previous), current)
    finally:
        panel.sleep()


def serve(path, model):
    summary = {}
    digest = None
    current_boot = boot_id()
    previous = None
    was_pairing = False
    partials = 0
    last_full = float("-inf")
    last_refresh = float("-inf")
    displayed_at = None
    previous_settings = None
    rotation_settings = None
    page, page_count = 0, 1
    next_page_at = None
    while True:
        try:
            summary, digest = read_snapshot(path)
        except (OSError, ValueError, RecursionError):
            pass  # Keep the visible last good snapshot until the next completed transfer.
        now = time.monotonic()
        clock = receipt_time(path, summary, digest, current_boot, now)
        settings = device_settings.load(path.parent)
        wall_time = int(time.time())
        if (displayed_at is None or settings != previous_settings
                or not 0 <= wall_time // 60 - displayed_at // 60 < settings["interval"]):
            displayed_at = wall_time
            previous_settings = settings
        pairing = pairing_image(path.parent, settings)
        if pairing is not None:
            rotation_settings = None
            image = pairing
        else:
            selected = settings.get("panel_rows", device_settings.DEFAULT_PANEL_ROWS)
            rotation = (selected, settings["interval"])
            if rotation != rotation_settings:
                rotation_settings = rotation
                page_count = len(device_settings.panel_pages(selected))
                page, next_page_at = 0, None
            elif next_page_at is not None and now >= next_page_at:
                page, next_page_at = (page + 1) % page_count, None
            image = render(summary, clock, settings, displayed_at, page)
        changed = previous is None or image.tobytes() != previous.tobytes()
        visible = not changed
        daily_full = now - last_full >= DAILY_FULL
        if (changed or daily_full) and (model == "bw-v4" or now - last_refresh >= MIN_FULL_INTERVAL):
            full = (model != "bw-v4" or previous is None or daily_full
                    or partials >= MAX_PARTIALS or was_pairing != (pairing is not None))
            # Waveshare's BUSY loops have no timeout. systemd retries a stuck refresh.
            signal.alarm(60)
            try:
                refresh(model, image, None if full else previous)
            finally:
                signal.alarm(0)
            if full:
                last_full, partials = now, 0
            else:
                partials += 1
            message = "e-paper full" if full else "e-paper partial"
            if pairing is None and page_count > 1:
                message += f" page {page + 1}/{page_count}"
            print(message, flush=True)
            previous, last_refresh, was_pairing = image, now, pairing is not None
            visible = True
        delay = 30
        if pairing is None and page_count > 1:
            after_draw = time.monotonic()
            if visible and next_page_at is None:
                # Start the dwell after the panel write, including a delayed full refresh on older models.
                next_page_at = after_draw + 60 * settings["interval"]
            if next_page_at is not None:
                delay = min(delay, max(0, next_page_at - after_draw))
        time.sleep(delay)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    default_summary = Path(os.environ["QUOTA_DESK_PANEL_DIR"]) / "summary.json" if "QUOTA_DESK_PANEL_DIR" in os.environ else SUMMARY
    parser.add_argument("--summary", type=Path, default=default_summary)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--panel", choices=DRIVERS)
    mode.add_argument("--preview", type=Path, metavar="PNG")
    args = parser.parse_args()
    if args.preview:
        summary, digest = read_snapshot(args.summary) if args.summary.exists() else ({}, None)
        now = time.time()
        current_boot = boot_id()
        if args.summary == SUMMARY and current_boot:
            now = receipt_time(args.summary, summary, digest, current_boot, time.monotonic())
        render(summary, now, device_settings.load(args.summary.parent)).save(args.preview, format="PNG")
    else:
        serve(args.summary, args.panel)


if __name__ == "__main__":
    main()
