import io
import json
from datetime import datetime
from itertools import product
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import display


NOW = 1732511400


def sample():
    return {"version": 1, "updated_at": NOW, "services": [
        {"id": "codex", "source": "oauth", "status": "ok", "last_success": NOW,
         "metrics": [{"label": "5h", "value": "75%"}, {"label": "7d", "value": "80%"}]},
        {"id": "gemini", "source": "cli", "status": "stale", "last_success": NOW - 300,
         "metrics": [{"label": name, "value": "100%"} for name in ("Pro", "Flash", "Lite")]},
        {"id": "deepseek", "source": "api", "status": "unavailable", "last_success": None, "metrics": []}
    ]}


class DisplayTest(unittest.TestCase):
    def test_all_three_including_failed_and_cached_service(self):
        rows = list(display.rows(sample(), NOW))
        self.assertEqual([r[0] for r in rows], ["Codex", "Gemini / CLI", "DeepSeek"])
        self.assertEqual(rows[0][2], "5h 75%    7d 80%")
        self.assertIn("過期", rows[1][1])
        self.assertIn("Flash 100%", rows[1][2])
        self.assertEqual(rows[2][1], "尚無資料")

    def test_missed_delivery_and_unsynchronized_clock(self):
        for now in (NOW + display.device_settings.stale_after(5), NOW - 120):
            self.assertIn("過期", next(display.rows(sample(), now))[1])

    def test_english_rows_timezone_dst_and_long_collection_interval(self):
        doc = sample()
        settings = {"timezone": "America/New_York", "language": "en", "interval": 30}
        doc["services"][1]["source"] = "web"
        for utc, expected in (("2026-03-08T04:45:00+00:00", "03/07 23:45"),
                              ("2026-03-08T06:45:00+00:00", "03/08 01:45"),
                              ("2026-03-08T07:45:00+00:00", "03/08 03:45")):
            stamp = int(datetime.fromisoformat(utc).timestamp())
            doc["services"][0]["last_success"] = stamp
            rows = list(display.rows(doc, stamp + 3600, settings))
            self.assertEqual(rows[0][1], expected)
            self.assertEqual(rows[1][0], "Gemini / Web")
            self.assertTrue(rows[1][1].startswith("Stale"))
            self.assertEqual(rows[2][1:], ("No data", "Unavailable"))
            boundary = stamp + display.device_settings.stale_after(30)
            self.assertEqual(next(display.rows(doc, boundary, settings))[1], "Stale  " + expected)

    def test_daemon_rereads_preferences_and_displays_updated_text(self):
        settings = {"language": "en", "timezone": "UTC", "interval": 60}
        wall = NOW - NOW % 3600
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            path = home / "summary.json"
            path.write_text(json.dumps(sample()))
            ticks = iter((0, 30, 180, 210))
            sleeps = 0

            def change_settings(_):
                nonlocal sleeps
                sleeps += 1
                if sleeps == 1:
                    display.device_settings.save(home, **settings)
                elif sleeps == 4:
                    raise KeyboardInterrupt

            with patch("display.receipt_time", return_value=NOW), patch("display.signal.alarm"), \
                    patch("display.time.time", return_value=wall), \
                    patch("display.time.monotonic", side_effect=ticks), \
                    patch("display.time.sleep", side_effect=change_settings), patch("display.refresh") as refresh, \
                    self.assertRaises(KeyboardInterrupt):
                display.serve(path, "bw-v4")
            frames = [call.args[1].tobytes() for call in refresh.call_args_list]
            self.assertEqual(frames, [display.render(sample(), NOW, displayed_at=wall).tobytes(),
                                      display.render(sample(), NOW, settings, wall).tobytes()])
            self.assertNotEqual(frames[0], frames[1])

    def test_wall_clock_and_last_success_have_independent_times(self):
        doc = sample()
        wall = int(datetime.fromisoformat("2026-03-08T07:45:00+00:00").timestamp())
        for zone, expected in (("America/New_York", "03:45"), ("Asia/Taipei", "15:45")):
            settings = {"language": "en", "timezone": zone, "interval": 5}
            with self.subTest(zone=zone), patch.object(display.ImageDraw.ImageDraw, "text", autospec=True) as writes:
                display.render(doc, float("inf"), settings, wall)
                labels = [call.args[2] for call in writes.call_args_list]
                self.assertTrue(any(expected in label for label in labels), labels)
                self.assertIn(next(display.rows(doc, float("inf"), settings))[1], labels)

    def test_clock_updates_without_a_snapshot_and_follows_interval_changes(self):
        wall = int(datetime.fromisoformat("2026-06-02T12:00:00+00:00").timestamp())
        elapsed = 0
        writes = []
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            display.device_settings.save(home, "UTC", "en", 3)

            def advance(seconds):
                nonlocal elapsed
                self.assertEqual(seconds, 30)
                elapsed += seconds
                if elapsed == 240:
                    display.device_settings.save(home, "Asia/Taipei", "en", 1)
                if elapsed > 330:
                    raise KeyboardInterrupt

            def record(model, image, previous=None):
                writes.append((elapsed, image.tobytes()))

            with patch("display.time.time", side_effect=lambda: wall + elapsed), \
                    patch("display.time.monotonic", side_effect=lambda: elapsed), \
                    patch("display.time.sleep", side_effect=advance), patch("display.signal.alarm"), \
                    patch("display.refresh", side_effect=record), self.assertRaises(KeyboardInterrupt):
                display.serve(home / "missing.json", "bw-v4")
            self.assertEqual([tick for tick, _ in writes], [0, 180, 240, 300])
            for tick, pixels in writes:
                zone, interval = ("UTC", 3) if tick < 240 else ("Asia/Taipei", 1)
                expected = display.render({}, float("inf"), {"timezone": zone, "language": "en", "interval": interval},
                                          wall + tick)
                self.assertEqual(pixels, expected.tobytes(), tick)

    def run_rotation(self, home, start, end, on_tick=None, model="bw-v4", write_seconds=0):
        tick, page = start, None
        writes = []
        real_render = display.render

        def draw(summary, now, settings, displayed_at, selected_page):
            nonlocal page
            page = selected_page
            return real_render(summary, now, settings, displayed_at, page)

        def advance(seconds):
            nonlocal tick
            tick += seconds
            if tick > end:
                raise KeyboardInterrupt
            if on_tick:
                on_tick(tick)

        def record(*_):
            nonlocal tick
            writes.append((tick, page))
            tick += write_seconds

        # Start mid-minute and jump the wall clock backwards. Rotation uses elapsed uptime.
        with patch("display.time.time", side_effect=lambda: NOW + tick + 48 - (3600 if tick >= 90 else 0)), \
                patch("display.time.monotonic", side_effect=lambda: 12345 + tick), \
                patch("display.time.sleep", side_effect=advance), patch("display.signal.alarm"), \
                patch("display.render", side_effect=draw), patch("display.refresh", side_effect=record), \
                self.assertRaises(KeyboardInterrupt):
            display.serve(home / "summary.json", model)
        return writes

    def test_rotation_updates_the_current_page_and_restarts_on_order_interval_and_reboot(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            selected = ["codex", "deepseek", "antigravity", "moonshot", "openrouter", "copilot", "grok"]
            display.device_settings.save(home, "UTC", "en", 1)
            display.device_settings.save_panel_rows(home, selected)

            def change(tick):
                if tick == 30:
                    (home / "summary.json").write_text(json.dumps(sample()))
                elif tick == 210:
                    display.device_settings.save_panel_rows(home, list(reversed(selected)))
                elif tick == 300:
                    display.device_settings.save(home, "UTC", "en", 3)

            writes = self.run_rotation(home, 0, 480, change)
            changes = [write for i, write in enumerate(writes) if not i or write[1] != writes[i - 1][1]]
            self.assertEqual(changes, [(0, 0), (60, 1), (120, 2), (180, 0), (270, 1), (300, 0), (480, 1)])
            self.assertIn((30, 0), writes)   # New summary is visible before the next page is due.
            self.assertIn((210, 0), writes)  # Reordering restarts the full interval on page zero.
            self.assertEqual(self.run_rotation(home, 500, 500), [(500, 0)])

    def test_rotation_waits_for_the_previous_page_to_reach_a_rate_limited_panel(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            display.device_settings.save(home, "UTC", "en", 1)
            display.device_settings.save_panel_rows(home, list(display.device_settings.PANEL_NAMES)[:7])
            self.assertEqual(self.run_rotation(home, 0, 540, model="bw-v2"),
                             [(0, 0), (180, 1), (360, 2), (540, 0)])

    def test_slow_in_page_refresh_preserves_the_next_deadline(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            display.device_settings.save(home, "UTC", "en", 1)
            display.device_settings.save_panel_rows(home, ["codex", "antigravity", "deepseek", "moonshot"])

            def new_summary(tick):
                if tick == 38:
                    (home / "summary.json").write_text(json.dumps(sample()))

            writes = self.run_rotation(home, 0, 68, new_summary, write_seconds=8)
            self.assertEqual(writes, [(0, 0), (38, 0), (68, 1)])

    def simulate_panel(self, model, observations):
        # Each observation is the monotonic time, a changed pixel's coordinate, and the page.
        timeline = iter(observations)
        current = next(timeline)
        writes = []

        def image(pixel):
            frame = display.Image.new("1", display.SIZE, 1)
            frame.putpixel((pixel, 0), 0)
            return frame

        def observe_next(seconds):
            nonlocal current
            self.assertEqual(seconds, 30)
            try:
                current = next(timeline)
            except StopIteration:
                raise KeyboardInterrupt

        def refresh(selected, frame, previous=None):
            self.assertEqual(selected, model)
            self.assertEqual(frame.tobytes(), image(current[1]).tobytes())
            mode = "full" if previous is None else "partial"
            if previous is not None:
                self.assertEqual(previous.tobytes(), image(writes[-1][1]).tobytes())
            writes.append((current[0], current[1], mode))

        with tempfile.TemporaryDirectory() as directory, patch("display.signal.alarm"), \
                patch("display.time.monotonic", side_effect=lambda: current[0]), \
                patch("display.time.sleep", side_effect=observe_next), \
                patch("display.receipt_time", return_value=NOW), \
                patch("display.pairing_image", side_effect=lambda *_: image(current[1]) if current[2] else None), \
                patch("display.render", side_effect=lambda *_: image(current[1])), \
                patch("display.refresh", side_effect=refresh), self.assertRaises(KeyboardInterrupt):
            display.serve(Path(directory) / "summary.json", model)
        return writes

    def test_v4_skips_unchanged_frames_and_rebases_after_five_partial_minute_updates(self):
        ticks = [(second, min(second // 60, 5), False) for second in range(0, 420, 30)]
        ticks.extend([(420, 6, False), (450, 6, False), (480, 7, False)])
        writes = self.simulate_panel("bw-v4", ticks)
        self.assertEqual(writes, [(0, 0, "full"), (60, 1, "partial"), (120, 2, "partial"),
                                  (180, 3, "partial"), (240, 4, "partial"), (300, 5, "partial"),
                                  (420, 6, "full"), (480, 7, "partial")])

    def test_v4_unchanged_screen_rebases_at_24_hours_from_last_full_refresh(self):
        ticks = [(0, 0, False), (60, 1, False), (86370, 1, False),
                 (86400, 1, False), (86430, 1, False)]
        self.assertEqual(self.simulate_panel("bw-v4", ticks),
                         [(0, 0, "full"), (60, 1, "partial"), (86400, 1, "full")])

    def test_v4_full_refresh_when_entering_and_leaving_pairing(self):
        ticks = [(0, 0, False), (60, 1, False), (90, 2, True), (120, 2, True),
                 (150, 1, False), (180, 3, False)]
        self.assertEqual(self.simulate_panel("bw-v4", ticks),
                         [(0, 0, "full"), (60, 1, "partial"), (90, 2, "full"),
                          (150, 1, "full"), (180, 3, "partial")])

    def test_older_panels_keep_three_minute_spacing_for_full_updates(self):
        ticks = [(0, 0, False), (60, 1, False), (120, 2, False), (180, 3, False), (360, 3, False)]
        for model in ("bw-v1", "bw-v2", "bw-v3"):
            with self.subTest(model=model):
                self.assertEqual(self.simulate_panel(model, ticks), [(0, 0, "full"), (180, 3, "full")])

    def test_cold_boot_reads_same_file_and_optional_service_stays_off_screen(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "summary.json"
            example = sample()
            example["services"].append({"id": "claude"})
            path.write_text(json.dumps(example))
            restored = display.read_summary(path)
            image = display.render(restored, NOW)
            self.assertEqual(len(list(display.rows(restored, NOW))), 3)
            self.assertEqual(image.size, (250, 122))
            self.assertEqual(image.mode, "1")
            self.assertNotEqual(image.tobytes(), display.render({}, NOW).tobytes())
            path.write_text('{"version":2}')
            with self.assertRaises(ValueError):
                display.read_summary(path)

    def test_pairing_on_panel_only_until_expiry_or_setup(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            (home / "tls.crt").write_text("-----BEGIN CERTIFICATE-----\nAQI=\n-----END CERTIFICATE-----")
            (home / "pair-display.json").write_text(json.dumps({"code": "12345678", "expires": NOW + 300}))
            with patch("display.time.time", return_value=NOW):
                self.assertEqual(display.pairing_image(home).size, (250, 122))
                settings = {"timezone": "UTC", "language": "en", "interval": 5}
                with patch.object(display.ImageDraw.ImageDraw, "text", autospec=True) as draw:
                    display.pairing_image(home, settings)
                lines = [call.args[2] for call in draw.call_args_list]
                self.assertIn("Setup · Open in browser", lines)
                self.assertIn("UTC", lines)
                self.assertIn("Code", lines)
                self.assertIn("Until 11/25 05:15 · Cert SHA-256 prefix", lines)
            with patch("display.time.time", return_value=NOW + 300):
                self.assertIsNone(display.pairing_image(home))
            (home / "admin-password.json").write_text("{}")
            with patch("display.time.time", return_value=NOW):
                self.assertIsNone(display.pairing_image(home))

    def test_custom_one_two_three_row_layouts_fit_the_glass(self):
        doc = sample()
        doc["services"][1]["source"] = "antigravity"
        claude = {"id": "claude", "source": "manual", "status": "ok", "last_success": NOW,
                  "metrics": [{"label": "5h", "value": "75%"}, {"label": "7d", "value": "90%"}]}
        doc["services"].append(claude)
        for language, source in product(("zh-Hant", "en"), ("manual", "auto")):
            claude["source"] = source
            for count in (1, 2, 3):
                settings = {**display.device_settings.DEFAULTS, "language": language,
                            "panel_rows": ["claude", "antigravity", "moonshot"][:count]}
                entries = list(display.rows(doc, NOW, settings))
                self.assertEqual([r[0] for r in entries], ["Claude · " + display.TEXT[language][source],
                                  "Gemini / Antigravity", "Moonshot / Kimi Open Platform"][:count])
                self.assertEqual(entries[0][2], "5h 75%    7d 90%")
                with patch.object(display.ImageDraw.ImageDraw, "text", autospec=True) as writes:
                    frame = display.render(doc, NOW, settings)
                boxes = []
                for call in writes.call_args_list:
                    draw, xy, label = call.args
                    left, top, right, bottom = draw.textbbox(xy, label, font=call.kwargs["font"], anchor=call.kwargs["anchor"])
                    self.assertTrue(0 <= left < right <= frame.width and 0 <= top < bottom <= frame.height, label)
                    for x0, y0, x1, y1 in boxes:
                        self.assertFalse(left < x1 and x0 < right and top < y1 and y0 < bottom, label)
                    boxes.append((left, top, right, bottom))

    def test_selected_providers_keep_their_values_in_order_at_each_reading_size(self):
        doc = sample()
        doc["services"][1].update(source="antigravity", metrics=[
            {"label": "5h", "value": "42%"}, {"label": "7d", "value": "91%"}])
        doc["services"][2].update(status="ok", last_success=NOW - 60,
                                  metrics=[{"label": "USD", "value": "12.02"}])
        values = {"codex": ("5h", "75%", "7d", "80%"), "antigravity": ("5h", "42%", "7d", "91%"),
                  "deepseek": ("USD", "12.02")}
        names = {"codex": "Codex", "antigravity": "Gemini", "deepseek": "DeepSeek"}
        selections = [["codex"], ["antigravity", "codex"], ["deepseek", "codex", "antigravity"]]
        for language in ("zh-Hant", "en"):
            digit_heights = []
            for selected in selections:
                with self.subTest(language=language, selected=selected):
                    settings = {"language": language, "timezone": "UTC", "interval": 5, "panel_rows": selected}
                    with patch.object(display.ImageDraw.ImageDraw, "text", autospec=True) as writes:
                        frame = display.render(doc, NOW, settings, displayed_at=NOW + 120)
                    labels = []
                    for call in writes.call_args_list:
                        draw, xy, label = call.args
                        box = draw.textbbox(xy, label, font=call.kwargs["font"], anchor=call.kwargs["anchor"])
                        labels.append((label, box))
                    all_text = " ".join(label for label, _ in labels)
                    self.assertIn(display.TEXT[language]["last"], all_text)
                    wall_clock = datetime.fromtimestamp(NOW + 120, display.ZoneInfo("UTC")).strftime("%H:%M")
                    self.assertIn(wall_clock, all_text)
                    visible_names = sorted((box[1], key) for key, prefix in names.items()
                                           for label, box in labels if label.startswith(prefix))
                    self.assertEqual([key for _, key in visible_names], selected)
                    for i, (top, key) in enumerate(visible_names):
                        bottom = visible_names[i + 1][0] if i + 1 < len(visible_names) else frame.height
                        row_text = " ".join(label for label, box in labels if top <= box[1] < bottom)
                        for part in values[key]:
                            self.assertIn(part, row_text)
                    for _, stamp, _ in display.rows(doc, NOW, settings):
                        for part in stamp.split():
                            self.assertIn(part, all_text)
                    codex_box, = [box for label, box in labels if "75%" in label]
                    digit_heights.append(codex_box[3] - codex_box[1])
                    if len(selected) == 1:
                        weekly_box, = [box for label, box in labels if "80%" in label]
                        self.assertLessEqual(codex_box[2], weekly_box[0])
                        self.assertLess(max(codex_box[1], weekly_box[1]), min(codex_box[3], weekly_box[3]))
                        last_label = display.TEXT[language]["last"]
                        footer, = [box for label, box in labels if last_label in label]
                        self.assertGreater(footer[1], max(codex_box[3], weekly_box[3]))
            self.assertGreater(digit_heights[0], digit_heights[1])
            self.assertGreater(digit_heights[1], digit_heights[2])

    def test_long_wayfinder_metrics_keep_values_and_mark_omitted_details(self):
        doc = sample()
        metrics = [{"label": "Req 30d", "value": "4520"}, {"label": "Tokens 30d", "value": "1234567"},
                   {"label": "Est USD 30d", "value": "126.34"}]
        doc["services"].append({"id": "wayfinder", "source": display.panel_source("wayfinder")[1],
                                "status": "ok", "last_success": NOW, "metrics": metrics})
        for count in (1, 2, 3):
            with self.subTest(count=count):
                settings = {**display.device_settings.DEFAULTS,
                            "panel_rows": ["wayfinder", "deepseek", "codex"][:count]}
                with patch.object(display.ImageDraw.ImageDraw, "text", autospec=True) as writes:
                    display.render(doc, NOW, settings, displayed_at=NOW)
                text = " ".join(call.args[2] for call in writes.call_args_list)
                self.assertIn("Req 30d", text)
                self.assertIn("4520", text)
                if count == 1:
                    for item in metrics[1:]:
                        self.assertIn(item["label"], text)
                        self.assertIn(item["value"], text)
                elif any(item["value"] not in text for item in metrics[1:]):
                    self.assertIn("…", text)

    def test_web_preview_uses_the_panel_feed_and_renderer_without_writing_or_opening_hardware(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            panel = home / "panel"
            panel.mkdir()
            doc = sample()
            (panel / "summary.json").write_text(json.dumps(doc))
            selections = [["deepseek"], ["antigravity", "codex"], ["codex", "deepseek", "antigravity"]]
            settings_path = home / display.device_settings.FILENAME
            with patch("display.pairing_image", side_effect=AssertionError), \
                    patch("display.refresh", side_effect=AssertionError), patch("display.time.time", return_value=NOW):
                for i, saved in enumerate(selections):
                    saved_settings = json.dumps({**display.device_settings.DEFAULTS, "panel_rows": saved})
                    settings_path.write_text(saved_settings)
                    draft = selections[(i + 1) % len(selections)]
                    for override, expected_rows in ((draft, draft), (None, saved)):
                        with self.subTest(saved=saved, draft=override):
                            prefs = {**display.device_settings.DEFAULTS, "panel_rows": expected_rows}
                            png = display.preview_png(home, override)
                            expected = display.render(doc, float("inf"), prefs, displayed_at=NOW)
                            with display.Image.open(io.BytesIO(png)) as image:
                                self.assertEqual((image.format, image.mode, image.size), ("PNG", "1", (250, 122)))
                                self.assertEqual(image.tobytes(), expected.tobytes())
                            self.assertEqual(settings_path.read_text(), saved_settings)
            self.assertEqual(set(home.iterdir()), {panel, settings_path})
            self.assertEqual([f.name for f in panel.iterdir()], ["summary.json"])

    def test_multi_page_draft_preview_matches_each_panel_page_at_the_same_instant(self):
        with tempfile.TemporaryDirectory() as tmp, patch("display.time.time", return_value=NOW):
            home = Path(tmp)
            doc = sample()
            (home / "summary.json").write_text(json.dumps(doc))
            selected = ["deepseek", "codex", "antigravity", "openrouter", "moonshot", "azureopenai", "openai"]
            for count in (4, 7):
                pages = display.device_settings.panel_pages(selected[:count])
                settings = {**display.device_settings.DEFAULTS, "panel_rows": selected[:count]}
                previews = []
                for page in range(len(pages)):
                    png = display.preview_png(home, selected[:count], page)
                    with display.Image.open(io.BytesIO(png)) as preview:
                        expected = display.render(doc, float("inf"), settings, NOW, page)
                        self.assertEqual(preview.tobytes(), expected.tobytes())
                        previews.append(preview.tobytes())
                self.assertEqual(len(set(previews)), len(pages))
                for invalid in (-1, len(pages), True, "1"):
                    with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                        display.preview_png(home, selected[:count], invalid)

    def test_page_number_and_clock_fit_in_both_languages_with_all_providers(self):
        selected = list(display.device_settings.PANEL_NAMES)
        total = len(display.device_settings.panel_pages(selected))
        for language in ("zh-Hant", "en"):
            settings = {"timezone": "America/Argentina/Buenos_Aires", "language": language,
                        "interval": 5, "panel_rows": selected}
            with patch.object(display.ImageDraw.ImageDraw, "text", autospec=True) as writes:
                display.render({}, NOW, settings, NOW, total - 1)
            boxes = []
            for call in writes.call_args_list:
                draw, xy, label = call.args
                if xy[1] >= 17:
                    continue
                box = draw.textbbox(xy, label, font=call.kwargs["font"], anchor=call.kwargs["anchor"])
                self.assertTrue(0 <= box[0] < box[2] <= 250 and 0 <= box[1] < box[3] <= 17, label)
                self.assertTrue(all(other[2] <= box[0] or box[2] <= other[0] for other in boxes), label)
                boxes.append(box)
            labels = " ".join(call.args[2] for call in writes.call_args_list)
            self.assertIn(f"{total}/{total}", labels)
            self.assertIn(datetime.fromtimestamp(NOW, display.ZoneInfo(settings["timezone"])).strftime("%H:%M"), labels)

    def test_auto_claude_retains_original_timestamp_and_never_fills_missing_values(self):
        doc = sample()
        claude = {"id": "claude", "source": "auto", "status": "unavailable", "last_success": None, "metrics": []}
        doc["services"].append(claude)
        for language, auto, no_data, unavailable, stale in (
                ("zh-Hant", "自動", "尚無資料", "暫時無法取得", "過期"),
                ("en", "Auto", "No data", "Unavailable", "Stale")):
            settings = {"timezone": "UTC", "language": language, "interval": 5,
                        "panel_rows": ["codex", "antigravity", "claude"]}
            claude.update(status="unavailable", last_success=None, metrics=[])
            name = "Claude · " + auto
            self.assertEqual(list(display.rows(doc, NOW, settings))[-1], (name, no_data, unavailable))
            empty_frame = display.render(doc, NOW, settings, displayed_at=NOW)
            claude.update(status="ok", last_success=NOW, metrics=[{"label": "5h", "value": "--"}])
            self.assertEqual(list(display.rows(doc, NOW, settings))[-1], (name, no_data, unavailable))
            claude.update(status="ok", last_success=NOW - 60,
                          metrics=[{"label": "5h", "value": "--"}, {"label": "7d", "value": "0%"}])
            stamp = datetime.fromtimestamp(NOW - 60, display.ZoneInfo("UTC")).strftime("%m/%d %H:%M")
            self.assertEqual(list(display.rows(doc, NOW, settings))[-1], (name, stamp, "5h --    7d 0%"))
            valid_frame = display.render(doc, NOW, settings, displayed_at=NOW)
            self.assertNotEqual(empty_frame.crop((0, 96, 250, 122)).tobytes(),
                                valid_frame.crop((0, 96, 250, 122)).tobytes())
            for status, now in (("stale", NOW), ("ok", NOW + display.device_settings.stale_after(5))):
                claude["status"] = status
                self.assertEqual(list(display.rows(doc, now, settings))[-1],
                                 (name, stale + "  " + stamp, "5h --    7d 0%"))

    def test_quota_and_setup_text_fit_panel_in_both_languages(self):
        doc = sample()
        doc["services"][1]["source"] = "antigravity"
        doc["services"][0]["metrics"] = [{"label": "M" * 32, "value": "M" * 32}]
        original_text = display.ImageDraw.ImageDraw.text
        boxes = []

        def record(draw, xy, label, **opts):
            box = draw.textbbox(xy, label, font=opts["font"], anchor=opts["anchor"])
            self.assertTrue(0 <= box[0] < box[2] <= 250 and 0 <= box[1] < box[3] <= 122, label)
            for other, (left, top, right, bottom) in boxes:
                overlap = left < box[2] and box[0] < right and top < box[3] and box[1] < bottom
                self.assertFalse(overlap, (label, other))
            boxes.append((label, box))
            return original_text(draw, xy, label, **opts)

        hostname = "w" * 63
        with tempfile.TemporaryDirectory() as directory, patch("display.time.time", return_value=NOW), \
                patch("display.socket.gethostname", return_value=hostname), \
                patch.object(display.ImageDraw.ImageDraw, "text", record):
            home = Path(directory)
            (home / "tls.crt").write_text("-----BEGIN CERTIFICATE-----\nAQI=\n-----END CERTIFICATE-----")
            (home / "pair-display.json").write_text(json.dumps({"code": "88888888", "expires": NOW + 300}))
            for language in ("en", "zh-Hant"):
                for zone in ("America/Argentina/Buenos_Aires", "Antarctica/DumontDUrville", "Asia/Taipei"):
                    with self.subTest(language=language, zone=zone):
                        settings = {"language": language, "timezone": zone, "interval": 5}
                        boxes.clear()
                        display.render(doc, NOW, settings)
                        self.assertIn(display.TEXT[language]["overflow"], [label for label, _ in boxes])
                        boxes.clear()
                        with patch("display.hashlib.sha256") as sha256:
                            sha256.return_value.hexdigest.return_value = "c" * 64
                            display.pairing_image(home, settings)
                        labels = [label for label, _ in boxes]
                        self.assertIn(f"https://{hostname}.local:8443", "".join(labels))
                        self.assertEqual(labels[-2:], ["CCCC CCCC CCCC CCCC"] * 2)

    def test_driver_full_refresh_and_sleep(self):
        for model in display.DRIVERS:
            with self.subTest(model=model), patch("display.importlib.import_module") as load:
                epd = load.return_value.EPD.return_value
                epd.width, epd.height = 122, 250
                epd.init.return_value = 0
                display.refresh(model, Mock(size=(250, 122)))
                args = {"bw-v1": (epd.lut_full_update,), "bw-v2": (epd.FULL_UPDATE,)}
                epd.init.assert_called_once_with(*args.get(model, ()))
                if model == "bw-v4":
                    epd.displayPartBaseImage.assert_called_once_with(epd.getbuffer.return_value)
                    epd.display.assert_not_called()
                else:
                    epd.display.assert_called_once_with(epd.getbuffer.return_value)
                epd.sleep.assert_called_once()


if __name__ == "__main__":
    unittest.main()
