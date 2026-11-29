"""網頁的更新公告（web/index.html 的 #changelog）：每次發版都要有一則，網頁才會跳出這版改了什麼。"""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

import helpers  # noqa: F401

from mapleexp import __version__

INDEX = Path(__file__).resolve().parents[1] / "web" / "index.html"


def changelog() -> list[dict]:
    html = INDEX.read_text(encoding="utf-8")
    block = re.search(r'<script type="application/json" id="changelog">(.*?)</script>', html, re.S)
    return json.loads(block.group(1))


def key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


class ChangelogTest(unittest.TestCase):
    def test_newest_entry_is_the_current_version(self):
        entries = changelog()
        self.assertEqual(entries[0]["v"], __version__,
                         "發版要在 web/index.html 的 #changelog 最上面加一則這一版的更新公告")

    def test_entries_are_well_formed_and_newest_first(self):
        entries = changelog()
        for entry in entries:
            self.assertRegex(entry["v"], r"^\d+\.\d+\.\d+$")
            self.assertRegex(entry["date"], r"^\d{4}-\d{2}-\d{2}$")
            self.assertTrue(entry["notes"] and all(isinstance(n, str) and n.strip() for n in entry["notes"]), entry["v"])
        versions = [key(e["v"]) for e in entries]
        self.assertEqual(versions, sorted(versions, reverse=True))
        self.assertEqual(len(versions), len(set(versions)))


if __name__ == "__main__":
    unittest.main()
