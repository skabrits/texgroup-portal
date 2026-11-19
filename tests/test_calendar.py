import json
import unittest
from datetime import datetime
from pathlib import Path
from xml.etree import ElementTree as ET

from adapters import calendar_feed, demo


EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
NOVEMBER = {"window_start": "2026-11-01", "window_end": "2026-12-31"}


def feed(body, **options):
    calendar = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\n" + body.strip() + "\r\nEND:VCALENDAR\r\n"
    return calendar_feed.pull({**NOVEMBER, "content": calendar, **options}, None, None)["records"]


def event(*lines):
    return "\n".join(("BEGIN:VEVENT", *lines, "END:VEVENT"))


def by_rid(rows):
    return {row["data"]["recurrence_id"]: row for row in rows}


class CalendarAdapterTests(unittest.TestCase):
    def test_ics_and_caldav_have_identical_snapshots(self):
        def fetch(method, url, *, headers=None, body=None):
            self.assertEqual((method, url), ("REPORT", "https://cloud.example.invalid/remote.php/dav/calendars/tech/hall/"))
            self.assertEqual(headers["Depth"], "1")
            report = ET.fromstring(body)
            window = report.find(".//" + calendar_feed.CAL + "time-range")
            self.assertEqual(window.attrib["start"], "20261031T210000Z")
            self.assertEqual(window.attrib["end"], "20261230T210000Z")
            return (EXAMPLES / "caldav.xml").read_bytes()

        ics = calendar_feed.pull({**NOVEMBER, "content": (EXAMPLES / "calendar.ics").read_bytes()}, None, None)
        caldav = calendar_feed.pull({**NOVEMBER, "kind": "caldav",
                                    "url": "https://cloud.example.invalid/remote.php/dav/calendars/tech/hall/"}, None, fetch)
        self.assertEqual(ics, caldav)
        self.assertTrue(ics["complete"])
        self.assertEqual(len(ics["records"]), 5)
        self.assertEqual(ics, calendar_feed.pull({**NOVEMBER, "content": (EXAMPLES / "calendar.ics").read_bytes()}, ics["cursor"], None))
        rows = by_rid(ics["records"])
        self.assertNotIn("2026-12-04T15:00:00Z", rows)
        moved = rows["2026-11-27T15:00:00Z"]["data"]
        self.assertEqual((moved["start"], moved["end"]), ("2026-11-28T14:00:00Z", "2026-11-28T15:30:00Z"))
        self.assertTrue(rows["2026-12-11T15:00:00Z"]["deleted"])
        day = rows[""]["data"]
        self.assertTrue(day["all_day"] and day["private"])
        self.assertEqual((day["start"], day["end"]), ("2026-11-24T21:00:00Z", "2026-11-25T21:00:00Z"))

    def test_move_cancel_and_remove_use_original_instance_key(self):
        master = event("UID:example", "SUMMARY:Original", "DTSTART:20261110T100000Z",
                       "DURATION:PT1H", "RRULE:FREQ=DAILY;COUNT=2")
        rid = "2026-11-11T10:00:00Z"
        first = by_rid(feed(master))[rid]
        override = event("UID:example", "RECURRENCE-ID:20261111T100000Z", "DTSTART:20261112T120000Z", "SUMMARY:Moved")
        second = by_rid(feed(master + "\n" + override))[rid]
        cancelled = event("UID:example", "RECURRENCE-ID:20261111T100000Z", "STATUS:CANCELLED")
        third = by_rid(feed(master + "\n" + cancelled))[rid]
        self.assertEqual(first["external_id"], second["external_id"])
        self.assertEqual(first["external_id"], third["external_id"])
        self.assertNotEqual(first["version"], second["version"])
        self.assertTrue(third["deleted"])
        self.assertEqual(third["data"]["title"], "Original")
        self.assertEqual(second["data"]["end"], "2026-11-12T13:00:00Z")
        self.assertEqual(feed(""), [])

    def test_errors_do_not_produce_a_snapshot(self):
        url = "https://calendar.example.invalid/"
        config = {"kind": "caldav", "url": url}
        bad_status = (EXAMPLES / "caldav.xml").read_bytes().replace(b"200 OK", b"403 Forbidden", 1)
        with self.assertRaisesRegex(ValueError, "Неполный"):
            calendar_feed.pull(config, "old", lambda *args, **kwargs: bad_status)
        broken = (EXAMPLES / "calendar.ics").read_text().replace("END:VCALENDAR", "")
        with self.assertRaisesRegex(ValueError, "не полностью"):
            calendar_feed.pull({"content": broken}, "old", None)
        with self.assertRaises(ConnectionError):
            def offline(*args, **kwargs):
                raise ConnectionError()
            calendar_feed.pull({"url": url}, "old", offline)
        with self.assertRaisesRegex(ValueError, "Неизвестный часовой пояс"):
            feed(event("UID:bad-zone", "DTSTART;TZID=Not/Configured:20261120T180000"))

    def test_recurring_all_day_exclusive_end_across_dst(self):
        rows = feed(event("UID:berlin-days", "CLASS:CONFIDENTIAL", "DTSTART;VALUE=DATE:20260328",
                          "RRULE:FREQ=DAILY;UNTIL=20260330"), timezone="Europe/Berlin",
                    window_start="2026-03-27", window_end="2026-04-01")
        rows = by_rid(rows)
        self.assertEqual(sorted(rows), ["2026-03-28", "2026-03-29", "2026-03-30"])
        day = rows["2026-03-29"]["data"]
        span = datetime.fromisoformat(day["end"]) - datetime.fromisoformat(day["start"])
        self.assertEqual(span.total_seconds() / 3600, 23)
        self.assertTrue(day["private"])

    def test_nonexistent_recurring_time_does_not_count(self):
        rows = feed(event("UID:dst", "DTSTART;TZID=Europe/Berlin:20260328T023000", "DURATION:PT30M",
                          "RRULE:FREQ=DAILY;COUNT=3"), window_start="2026-03-26", window_end="2026-04-02")
        self.assertEqual(sorted(by_rid(rows)), ["2026-03-28T01:30:00Z", "2026-03-30T00:30:00Z", "2026-03-31T00:30:00Z"])

    def test_range_moves_following_instances(self):
        rows = feed(event("UID:set", "DTSTART:20261101T100000Z", "DURATION:PT1H", "RRULE:FREQ=DAILY;COUNT=4") +
                    "\n" + event("UID:set", "RECURRENCE-ID;RANGE=THISANDFUTURE:20261102T100000Z",
                                  "DTSTART:20261102T120000Z", "DURATION:PT2H", "SUMMARY:Новый график"))
        following = by_rid(rows)["2026-11-03T10:00:00Z"]["data"]
        self.assertEqual((following["start"], following["end"]), ("2026-11-03T12:00:00Z", "2026-11-03T14:00:00Z"))
        self.assertEqual(following["title"], "Новый график")

    def test_vtimezone_rdate_and_folding(self):
        zone = "\n".join(("BEGIN:VTIMEZONE", "TZID:Local/Campus", "X-LIC-LOCATION:Campus",
                          "BEGIN:STANDARD", "DTSTART:19700101T000000", "TZOFFSETFROM:+0430", "TZOFFSETTO:+0430",
                          "END:STANDARD", "END:VTIMEZONE"))
        rows = feed(zone + "\n" + event("UID:campus", "SUMMARY:Лек\n ция\\, зал",
                                        "DTSTART;TZID=\"Local/Campus\":20261102T173000", "DURATION:PT15M",
                                        "RDATE;VALUE=PERIOD:20261103T130000Z/20261103T143000Z"))
        rows = by_rid(rows)
        self.assertEqual(rows["2026-11-02T13:00:00Z"]["data"]["title"], "Лекция, зал")
        self.assertEqual(rows["2026-11-03T13:00:00Z"]["data"]["end"], "2026-11-03T14:30:00Z")

    def test_moved_in_from_outside_window(self):
        original = event("UID:visit", "DTSTART:20261002T120000Z", "DURATION:PT1H",
                         "RRULE:FREQ=WEEKLY;COUNT=3", "TRANSP:TRANSPARENT")
        override = event("UID:visit", "RECURRENCE-ID:20261016T120000Z", "DTSTART:20261115T180000Z")
        rows = feed(original + "\n" + override)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["data"]["recurrence_id"], "2026-10-16T12:00:00Z")
        self.assertTrue(rows[0]["data"]["transparent"])

    def test_standalone_edit_and_cancellation_without_dtstart(self):
        old = feed(event("UID:talk", "DTSTART:20261102T100000Z", "DTEND:20261102T110000Z"))[0]
        edit = feed(event("UID:talk", "DTSTART:20261107T100000Z", "DTEND:20261107T110000Z"))[0]
        cancel = feed(event("UID:talk", "SEQUENCE:2", "STATUS:CANCELLED"))[0]
        self.assertEqual(len({r["external_id"] for r in (old, edit, cancel)}), 1)
        self.assertEqual(len({r["version"] for r in (old, edit, cancel)}), 3)
        self.assertTrue(cancel["deleted"])

    def test_zero_duration_and_boundary(self):
        rows = feed(event("UID:a", "DTSTART:20261102T000000Z") + "\n" +
                    event("UID:b", "DTSTART:20261101T230000Z", "DTEND:20261102T000000Z") + "\n" +
                    event("UID:c", "DTSTART:20261103T000000Z"),
                    window_start="2026-11-02T00:00:00Z", window_end="2026-11-03T00:00:00Z")
        self.assertEqual([row["data"]["uid"] for row in rows], ["a"])
        self.assertEqual(rows[0]["data"]["start"], rows[0]["data"]["end"])


class DemoAdapterTests(unittest.TestCase):
    def test_incremental_snapshot_and_tombstone(self):
        fixture = json.loads((EXAMPLES / "demo-feed.json").read_text())
        config = {"url": "https://demo.example.invalid/feed.json"}
        def fetch(method, url, *, headers):
            self.assertEqual((method, url), ("GET", config["url"]))
            return json.dumps(fixture, ensure_ascii=False).encode()
        first = demo.pull(config, None, fetch)
        self.assertEqual({row["entity"] for row in first["records"]}, {"calendar", "equipment"})
        self.assertTrue(first["complete"])
        self.assertEqual(demo.pull(config, first["cursor"], fetch)["records"], [])
        fixture["equipment"][0]["title"] += " A"
        fixture["sessions"].clear()
        next_batch = demo.pull(config, first["cursor"], fetch)
        self.assertFalse(next_batch["complete"])
        self.assertEqual(len(next_batch["records"]), 2)
        deleted = next(row for row in next_batch["records"] if row.get("deleted"))
        self.assertEqual((deleted["entity"], deleted["external_id"]), ("calendar", "hall-workshop"))

    def test_partial_demo_response_fails(self):
        with self.assertRaisesRegex(ValueError, "sessions"):
            demo.pull({"url": "https://demo.example.invalid/feed"}, None,
                      lambda *args, **kwargs: b'{"equipment":[]}')


if __name__ == "__main__":
    unittest.main()
