"""Answering from the phone (lib/remote.py): only well-formed answers get
through, nothing secret goes out, and without ekatva nothing changes."""
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "lib"))
import remote  # noqa: E402  (pure Python: no GTK needed, so CI runs it)


def answer(**kw):
    return json.dumps({"t": "answer", **kw})


class ParseAnswer(unittest.TestCase):
    def test_secrets_typed_on_the_phone(self):
        # Only secrets asked: no command, no password.
        self.assertEqual(remote.parse_answer(answer(approve=True, allow=[], secrets=["tok-123"]), 0, root=[], n_secrets=1),
                         {"approve": True, "allow": [], "password": None, "secrets": ["tok-123"]})
        # Each asked secret must be given, none empty.
        self.assertIsNone(remote.parse_answer(answer(approve=True, allow=[], secrets=[]), 0, root=[], n_secrets=1))
        self.assertIsNone(remote.parse_answer(answer(approve=True, allow=[], secrets=[""]), 0, root=[], n_secrets=1))
        self.assertIsNone(remote.parse_answer(answer(approve=True, allow=[]), 0, root=[], n_secrets=1))
        # With a root command: the password too.
        self.assertEqual(remote.parse_answer(answer(approve=True, allow=[0], password="pw", secrets=["k"]), 1, root=[0],
                                             n_secrets=1),
                         {"approve": True, "allow": [0], "password": "pw", "secrets": ["k"]})
        # A no carries none of it.
        self.assertEqual(remote.parse_answer(answer(approve=False, allow=[], secrets=["k"]), 0, root=[], n_secrets=1),
                         {"approve": False, "allow": [], "password": None, "secrets": []})

    def test_approval_with_password_and_commands(self):
        self.assertEqual(remote.parse_answer(answer(approve=True, allow=[1, 0, 1], password="pw"), 3),
                         {"approve": True, "allow": [0, 1], "password": "pw", "secrets": []})

    def test_denial_carries_nothing(self):
        self.assertEqual(remote.parse_answer(answer(approve=False, allow=[0], password="pw"), 2),
                         {"approve": False, "allow": [], "password": None, "secrets": []})

    def test_rejects_malformed(self):
        for bad in ["not json", json.dumps([1]), json.dumps({"t": "other", "approve": True}),
                    answer(approve="yes", allow=[0], password="pw"),
                    answer(approve=True, allow="0", password="pw"),
                    answer(approve=True, allow=[True], password="pw"),
                    answer(approve=True, allow=[0], password=""),
                    answer(approve=True, allow=[0], password="a\nb"),
                    answer(approve=True, allow=[0], password="x" * 2000),
                    answer(approve=True, allow=[0]),
                    answer(approve=True, allow=[7], password="pw")]:  # no command in range
            self.assertIsNone(remote.parse_answer(bad, 2), bad)

    def test_user_commands_need_no_password(self):
        # commands 0 and 2 run as root, 1 as the user
        self.assertEqual(remote.parse_answer(answer(approve=True, allow=[1]), 3, root=[0, 2]),
                         {"approve": True, "allow": [1], "password": None, "secrets": []})
        # a password sent along with them is dropped, never kept
        self.assertEqual(remote.parse_answer(answer(approve=True, allow=[1], password="pw"), 3, root=[0, 2]),
                         {"approve": True, "allow": [1], "password": None, "secrets": []})
        # any root command in the answer still needs it
        self.assertIsNone(remote.parse_answer(answer(approve=True, allow=[0, 1]), 3, root=[0, 2]))
        self.assertEqual(remote.parse_answer(answer(approve=True, allow=[0, 1], password="pw"), 3, root=[0, 2]),
                         {"approve": True, "allow": [0, 1], "password": "pw", "secrets": []})

    def test_path_comes_from_the_uid_not_the_environment(self):
        os.environ["XDG_RUNTIME_DIR"] = "/tmp/evil"
        self.assertEqual(remote.socket_path(1000), "/run/user/1000/ekatva-root.sock")
        self.assertTrue(remote.socket_path().startswith(f"/run/user/{os.getuid()}/"))


class Bridge(unittest.TestCase):
    def test_without_ekatva_nothing_happens(self):
        r = remote.Remote.start({"commands": [{"cmd": "id", "why": ""}]}, lambda a: None, path="/nonexistent/x.sock")
        self.assertFalse(r.connected)
        r.send({"t": "done"})  # harmless
        r.close()

    def test_offered_again_when_ekatva_comes_back(self):
        """ekatva restarts while the request waits: the line is made again and
        the request offered anew; the phone's answer still arrives. Once
        answered, it isn't offered again."""
        d = tempfile.mkdtemp()
        path = os.path.join(d, "s.sock")
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(path)
        srv.listen(4)
        got, answers = [], []

        def first():
            conn, _ = srv.accept()
            got.append(json.loads(conn.makefile("rb").readline()))
            conn.close()           # ekatva went away

        threading.Thread(target=first, daemon=True).start()
        old_retry = remote.Remote.RETRY
        remote.Remote.RETRY = 0.05
        try:
            r = remote.Remote.start({"id": "r", "via": "anumati", "requester": "claude", "reason": "x",
                                     "commands": [{"cmd": "id", "why": "who"}]}, answers.append, path=path)
            # Back: it's offered again, and the answer from there arrives.
            conn, _ = srv.accept()
            f = conn.makefile("rwb")
            got.append(json.loads(f.readline()))
            f.write((answer(approve=False, allow=[]) + "\n").encode())
            f.flush()
            for _ in range(100):
                if answers:
                    break
                time.sleep(0.02)
            self.assertEqual([g["t"] for g in got], ["request", "request"])
            self.assertEqual(answers, [{"approve": False, "allow": [], "password": None, "secrets": []}])
            # Answered and ended: gone, and never offered again.
            r.send({"t": "done", "status": "denied"})
            conn.close()
            srv.settimeout(0.4)
            with self.assertRaises(socket.timeout):
                srv.accept()
            r.close()
        finally:
            remote.Remote.RETRY = old_retry
            srv.close()

    def test_round_trip_with_a_fake_ekatva(self):
        d = tempfile.mkdtemp()
        path = os.path.join(d, "s.sock")
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(path)
        srv.listen(1)
        got, answers = [], []

        def ekatva():
            conn, _ = srv.accept()
            f = conn.makefile("rwb")
            got.append(json.loads(f.readline()))
            f.write((answer(approve=True, allow=[0], password="hunter2") + "\n").encode())
            f.write(b"garbage\n")
            f.flush()
            got.append(json.loads(f.readline()))
            conn.close()

        t = threading.Thread(target=ekatva, daemon=True)
        t.start()
        r = remote.Remote.start({"id": "r", "via": "anumati", "requester": "claude", "reason": "x",
                                 "commands": [{"cmd": "id", "why": "who"}]}, answers.append, path=path)
        self.assertTrue(r.connected)
        for _ in range(100):
            if answers:
                break
            time.sleep(0.01)
        self.assertEqual(answers, [{"approve": True, "allow": [0], "password": "hunter2", "secrets": []}])
        r.send({"t": "done", "status": "completed"})
        t.join(2)
        self.assertEqual(got[0]["t"], "request")
        self.assertEqual(got[0]["commands"], [{"cmd": "id", "why": "who"}])
        self.assertEqual(got[1], {"t": "done", "status": "completed"})
        # The window never sends a password out.
        self.assertNotIn("password", json.dumps(got))
        r.close()
        srv.close()


if __name__ == "__main__":
    unittest.main()


class ParseAskAnswer(unittest.TestCase):
    """A question's answer from the phone (ask_user)."""
    QS = [{"multiSelect": False, "options": [{"label": "a"}, {"label": "b"}]},
          {"multiSelect": True, "options": [{"label": "x"}, {"label": "y"}, {"label": "z"}]}]

    def test_picks_and_words(self):
        got = remote.parse_ask_answer(answer(answers=[{"picks": [1], "text": None},
                                                      {"picks": [2, 0, 9], "text": "  and w  "}]), self.QS)
        self.assertEqual(got, {"answers": [{"picks": [1], "text": None}, {"picks": [0, 2], "text": "and w"}]})

    def test_dismissed(self):
        self.assertEqual(remote.parse_ask_answer(answer(approve=False), self.QS), {"dismissed": True})

    def test_rejects_malformed(self):
        for bad in [answer(answers=[{"picks": [0]}]),                                  # one short
                    answer(answers=[{"picks": [0, 1]}, {"picks": [0]}]),                # two in pick-one
                    answer(answers=[{"picks": []}, {"picks": [0]}]),                    # nothing for one
                    answer(answers=[{"picks": [True]}, {"picks": [0]}]),
                    answer(answers=[{"picks": [0], "text": 5}, {"picks": [0]}]),
                    "not json"]:
            self.assertIsNone(remote.parse_ask_answer(bad, self.QS), bad)
