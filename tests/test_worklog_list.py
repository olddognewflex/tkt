"""TKT-126: `tkt worklog KEY --list` reads a ticket's recorded worklog
entries back, oldest first. The markdown adapter reads the shared
`worklog.jsonl` sidecar; other providers inherit an empty default.

Run from the repo root:

    python3 -m unittest tests.test_worklog_list
"""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from adapters.base import Adapter  # noqa: E402
from adapters.markdown import MarkdownAdapter  # noqa: E402
from core import cli  # noqa: E402
from core.config import Config  # noqa: E402
from core.errors import UsageError  # noqa: E402

ROLES = {"todo": "To Do", "in_progress": "In Progress", "review": "In Review",
         "done": "Done"}

CONFIG_TOML = """\
[ticketing]
provider = "markdown"
project  = "TKT"

[markdown]
board_dir = "board"
state_dir = "state"
me        = "raymond"

[board.roles]
todo        = "To Do"
in_progress = "In Progress"
review      = "In Review"
done        = "Done"

[queries]
all = 'ORDER BY key ASC'

[timetracking]
provider = "local"
"""


def row(id_, key, lane="In Progress", role="in_progress", seconds=120,
        started="2026-06-15T06:31:28Z", note="", **extra):
    d = {"id": id_, "key": key, "role": role, "lane": lane,
         "seconds": seconds, "started": started, "note": note}
    d.update(extra)
    return json.dumps(d)


class _Base(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.config_path = self.tmp / "config.toml"
        self.config_path.write_text(CONFIG_TOML, encoding="utf-8")
        self.state = self.tmp / "state"
        cfg = Config({"ticketing": {"provider": "markdown", "project": "TKT"},
                      "markdown": {"board_dir": str(self.tmp / "board"),
                                   "state_dir": str(self.state),
                                   "me": "raymond"},
                      "board": {"roles": dict(ROLES)},
                      "queries": {"all": "ORDER BY key ASC"},
                      "timetracking": {"provider": "local"}},
                     self.config_path)
        self.a = MarkdownAdapter(cfg)

    def sidecar(self, *lines):
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "worklog.jsonl").write_text(
            "".join(f"{ln}\n" for ln in lines))

    def read(self, key):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            entries = self.a.worklogs(key)
        return entries, err.getvalue()


class MarkdownWorklogs(_Base):

    def test_no_sidecar_is_empty(self):
        entries, err = self.read("TKT-1")
        self.assertEqual(entries, [])
        self.assertEqual(err, "")
        self.assertFalse(self.state.exists(), "a read must not create state")

    def test_filters_to_the_key(self):
        self.sidecar(row("1", "TKT-1"), row("2", "TKT-2"), row("3", "TKT-10"),
                     row("4", "TKT-1", lane="In Review", role="review"))
        entries, _ = self.read("TKT-1")
        self.assertEqual([e.id for e in entries], ["1", "4"])
        self.assertTrue(all(e.key == "TKT-1" for e in entries))

    def test_file_order_is_kept(self):
        # Append order is chronological; ids and timestamps aren't re-sorted.
        self.sidecar(row("9", "TKT-1", started="2026-06-15T09:00:00Z"),
                     row("2", "TKT-1", started="2026-06-15T08:00:00Z"))
        entries, _ = self.read("TKT-1")
        self.assertEqual([e.id for e in entries], ["9", "2"])

    def test_entry_shape(self):
        self.sidecar(row("1", "TKT-1", seconds=3900, note="did it"))
        (e,), _ = self.read("TKT-1")
        self.assertEqual(e.to_dict(), {
            "key": "TKT-1", "id": "1", "role": "in_progress",
            "lane": "In Progress", "seconds": 3900, "human": "1h 5m",
            "started": "2026-06-15T06:31:28Z", "note": "did it",
            "billable": None,
        })

    def test_billable_passed_through_only_when_bool(self):
        self.sidecar(row("1", "TKT-1", billable=True),
                     row("2", "TKT-1", billable=False),
                     row("3", "TKT-1", billable="yes"))
        entries, _ = self.read("TKT-1")
        self.assertEqual([e.billable for e in entries], [True, False, None])

    def test_missing_note_is_empty(self):
        self.sidecar(json.dumps({"id": "1", "key": "TKT-1", "role": "todo",
                                 "lane": "To Do", "seconds": 60}))
        (e,), _ = self.read("TKT-1")
        self.assertEqual((e.note, e.started), ("", ""))

    def test_malformed_lines_are_skipped_with_warning(self):
        self.sidecar(row("1", "TKT-1"),
                     "{not json",
                     "",
                     "[1, 2]",
                     row("2", "TKT-1", seconds="lots"),
                     row("3", "TKT-1", seconds=-5),
                     row("4", "TKT-1", seconds=True),
                     json.dumps({"key": "TKT-1", "id": "6"}),
                     row("5", "TKT-1"))
        entries, err = self.read("TKT-1")
        self.assertEqual([e.id for e in entries], ["1", "5"])
        warned = [ln for ln in err.splitlines() if ln]
        self.assertEqual(len(warned), 6, err)        # blank line is silent
        self.assertIn("worklog.jsonl line 2", warned[0])
        self.assertIn("line 5", warned[2])
        self.assertIn("line 8", warned[5])           # missing seconds

    def test_explicit_zero_seconds_is_kept(self):
        self.sidecar(row("1", "TKT-1", seconds=0))
        entries, err = self.read("TKT-1")
        self.assertEqual([(e.id, e.seconds) for e in entries], [("1", 0)])
        self.assertEqual(err, "")

    def test_bad_seconds_on_other_keys_is_silent(self):
        self.sidecar(row("1", "TKT-2", seconds="lots"), row("2", "TKT-1"))
        entries, err = self.read("TKT-1")
        self.assertEqual([e.id for e in entries], ["2"])
        self.assertEqual(err, "")

    def test_reads_even_when_time_tracking_is_off(self):
        # A display read, like lane-time --read-only.
        self.a.config.timetracking = {"provider": "none"}
        self.sidecar(row("1", "TKT-1"))
        entries, _ = self.read("TKT-1")
        self.assertEqual(len(entries), 1)

    def test_round_trips_a_recorded_worklog(self):
        (self.tmp / "board").mkdir()
        (self.tmp / "board" / "TKT-1.md").write_text(
            "---\ntype: Story\nstatus: To Do\n---\n# TKT-1\n")
        self.a.transition("TKT-1", "in_progress")
        wl = self.a.worklog("TKT-1", "in_progress", note="first pass")
        (e,), _ = self.read("TKT-1")
        self.assertEqual((e.id, e.lane, e.seconds, e.note),
                         (wl.worklog_id, "In Progress", wl.seconds, "first pass"))

    def test_bad_key_rejected(self):
        with self.assertRaises(UsageError):
            self.a.worklogs("../secret")


class DefaultAdapter(unittest.TestCase):

    def test_base_default_is_empty(self):
        class Bare(Adapter):
            def whoami(self): return ""
            def list(self, tier=None, query=None, all_projects=False): return []
            def view(self, key): raise NotImplementedError
            def transition(self, key, role): pass
            def comment(self, key, body): pass
            def blockers(self, key): return []
            def worklog(self, key, from_role, note="", billable=False): raise NotImplementedError
            def lane_time(self, key, role, read_only=False): raise NotImplementedError
            def doctor(self): return []

        self.assertEqual(Bare.__new__(Bare).worklogs("TKT-1"), [])


class Cli(_Base):

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--config", str(self.config_path), *argv])
        return code, out.getvalue(), err.getvalue()

    def test_json_list(self):
        self.sidecar(row("1", "TKT-1", note="a"), row("2", "TKT-2"))
        code, out, err = self.run_cli("--json", "worklog", "TKT-1", "--list")
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        self.assertEqual([d["id"] for d in data], ["1"])
        self.assertEqual(data[0]["human"], "0h 2m")

    def test_json_empty_is_empty_array(self):
        code, out, err = self.run_cli("--json", "worklog", "TKT-1", "--list")
        self.assertEqual((code, json.loads(out)), (0, []), err)

    def test_human_lines(self):
        self.sidecar(row("1", "TKT-1", note="did it"),
                     row("2", "TKT-1", lane="In Review", role="review"))
        code, out, _ = self.run_cli("worklog", "TKT-1", "--list")
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines(), [
            "TKT-1  In Progress: 0h 2m  2026-06-15T06:31:28Z  did it",
            "TKT-1  In Review: 0h 2m  2026-06-15T06:31:28Z",
        ])

    def test_human_empty(self):
        code, out, _ = self.run_cli("worklog", "TKT-1", "--list")
        self.assertEqual((code, out.strip()), (0, "(no worklogs)"))

    def test_list_rejects_write_flags(self):
        for flags in (["--from-role", "todo"], ["--note", "x"],
                      ["--billable"], ["--no-billable"],
                      # Presence, not value: an empty string is still supplied.
                      ["--note", ""], ["--from-role", ""], ["--note="]):
            with self.subTest(flags=flags):
                code, out, err = self.run_cli("worklog", "TKT-1", "--list", *flags)
                self.assertEqual(code, UsageError.exit_code)
                self.assertEqual(out, "")
                self.assertIn(flags[0].split("=")[0], err)

    def test_record_still_requires_from_role(self):
        code, _, err = self.run_cli("worklog", "TKT-1")
        self.assertEqual(code, UsageError.exit_code)
        self.assertIn("--from-role", err)


if __name__ == "__main__":
    unittest.main()
