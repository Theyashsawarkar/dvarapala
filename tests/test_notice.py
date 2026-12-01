"""The notifications around a request (lib/dialog.py): the "Approval
requested" one goes even when the answer is quicker than its id, and the end
of a run is told the right way (a failure or a stop always; a fine run only
to replace the "running" one posted when the phone approved it). Nothing is
shown: the helpers are recorded instead. Needs GTK (skipped without it)."""
import os
import sys
import tempfile
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "lib"))
try:
    import dialog  # noqa: E402
    from gi.repository import GLib  # noqa: E402
except (ImportError, ValueError):
    dialog = None


@unittest.skipIf(dialog is None, "needs GTK 4 and libadwaita")
class Notices(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.spawn = dialog.spawn
        dialog.spawn = lambda argv: self.calls.append(argv)
        self.cls = next(c for c in vars(dialog).values() if isinstance(c, type) and hasattr(c, "tell_end"))

    def tearDown(self):
        dialog.spawn = self.spawn

    def test_an_answer_quicker_than_the_notice_id_still_closes_it(self):
        d = tempfile.mkdtemp()
        dialog.close_notice(d)
        GLib.timeout_add(400, lambda: open(os.path.join(d, "notice-id"), "w").write("42") and False)
        loop = GLib.MainLoop()
        GLib.timeout_add(2000, loop.quit)
        loop.run()
        self.assertTrue(any(a[-1] == "42" and "CloseNotification" in " ".join(a) for a in self.calls))
        self.assertFalse(os.path.exists(os.path.join(d, "notice-id")))

    def end(self, status, results, running=None, message="the runner went away"):
        self.calls.clear()
        req = types.SimpleNamespace(requester="Claude Code", id="r1")
        self.cls.tell_end(types.SimpleNamespace(req=req, results=results, running_id=running), status, message)
        return [" ".join(a) for a in self.calls]

    def test_how_a_run_ended(self):
        ok = [{"state": "ok", "command": "true"}]
        bad = [{"state": "failed", "exit_code": 3, "command": "false"}]
        self.assertEqual(self.end("completed", ok), [], "a fine run answered here says nothing")
        done = self.end("completed", ok, running="7")
        self.assertEqual(len(done), 1)
        self.assertIn("-r 7", done[0])
        self.assertIn("Done for Claude Code", done[0])
        failed = self.end("completed", bad)
        self.assertIn("Exit 3", failed[0])
        self.assertIn("critical", failed[0])
        stopped = self.end("error", ok, running="7")
        self.assertIn("stopped", stopped[0])
        self.assertIn("the runner went away", stopped[0])
        self.assertEqual(self.end("denied", []), [])


@unittest.skipIf(dialog is None, "needs GTK 4 and libadwaita")
class Shown(unittest.TestCase):
    def test_what_you_read_is_what_runs(self):
        # A bidi override, an escape and a zero-width space are shown, not obeyed.
        self.assertEqual(dialog.shown("rm x\u202eexe.txt\x1b[2J\u200b"),
                         "rm x\\u202eexe.txt\\u001b[2J\\u200b")
        # New lines and tabs in a command stay; plain Unicode too.
        self.assertEqual(dialog.shown("a\n\tb é ✓"), "a\n\tb é ✓")


if __name__ == "__main__":
    unittest.main()
