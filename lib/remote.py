"""Answering from the phone, through ekatva (github.com/Theyashsawarkar/ekatva).

When ekatva runs, its socket is /run/user/<uid>/ekatva-root.sock. The
window hands it the request (what it shows, nothing more); ekatva shows it
on your paired phone, and your answer there (which commands, and your
password) comes back here, where it goes through exactly the same steps as
typing it in the window: the sudo check, then the runner.

Only answers flow in; nothing secret flows out. The path comes from the
uid, never from the environment, which the agent asking controls. Pure
Python, no GTK, so CI tests it.
"""
import json
import os
import socket
import threading
import time

MAX_PASSWORD = 1024
MAX_LINE = 64 * 1024


def socket_path(uid=None):
    return f"/run/user/{os.getuid() if uid is None else uid}/ekatva-root.sock"


MAX_SECRET = 16 * 1024


def parse_answer(line, n_commands, root=None, n_secrets=0):
    """A validated answer, or None for anything malformed.

    {"approve": bool, "allow": [indexes], "password": str|None, "secrets": [str]}

    `root`: the indexes of the commands that need the password (dvarapala's
    "as": "root"; None means all of them). Approving only the others needs
    no password, and any password sent with them is dropped.
    `n_secrets`: how many secrets the request asks for; a yes must give each
    (typed on the phone, as they would be in this window).
    """
    try:
        msg = json.loads(line)
    except ValueError:
        return None
    if not isinstance(msg, dict) or msg.get("t") != "answer" or not isinstance(msg.get("approve"), bool):
        return None
    allow = msg.get("allow")
    if not isinstance(allow, list) or not all(isinstance(i, int) and not isinstance(i, bool) for i in allow):
        return None
    allow = sorted({i for i in allow if 0 <= i < n_commands})
    if not msg["approve"]:
        return {"approve": False, "allow": [], "password": None, "secrets": []}
    secrets = []
    if n_secrets:
        secrets = msg.get("secrets")
        if (not isinstance(secrets, list) or len(secrets) != n_secrets
                or not all(isinstance(x, str) and x and len(x) <= MAX_SECRET and "\0" not in x for x in secrets)):
            return None
    if not allow:
        # Only secrets asked (no command): nothing to run, nothing needs the password.
        return {"approve": True, "allow": [], "password": None, "secrets": secrets} if n_secrets else None
    if root is not None and not set(allow) & set(root):
        return {"approve": True, "allow": allow, "password": None, "secrets": secrets}
    pw = msg.get("password")
    if not isinstance(pw, str) or not pw or len(pw) > MAX_PASSWORD or "\n" in pw or "\0" in pw:
        return None
    return {"approve": True, "allow": allow, "password": pw, "secrets": secrets}


MAX_TEXT = 2000


def parse_ask_answer(line, questions):
    """A validated answer to a question (dvarapala's ask_user), or None.

    {"t": "answer", "answers": [{"picks": [option indexes], "text": str|None}, ...]}
    one per question, in order; or {"t": "answer", "approve": false}: dismissed.
    `questions`: the asked ones ({"multiSelect", "options"}). Each answer needs
    a pick or words; a pick-one question takes at most one pick.
    Returns {"dismissed": True} or {"answers": [{"picks": [...], "text": str|None}]}.
    """
    try:
        msg = json.loads(line)
    except ValueError:
        return None
    if not isinstance(msg, dict) or msg.get("t") != "answer":
        return None
    if msg.get("approve") is False:
        return {"dismissed": True}
    answers = msg.get("answers")
    if not isinstance(answers, list) or len(answers) != len(questions):
        return None
    out = []
    for a, q in zip(answers, questions):
        if not isinstance(a, dict):
            return None
        picks = a.get("picks", [])
        if not isinstance(picks, list) or not all(isinstance(i, int) and not isinstance(i, bool) for i in picks):
            return None
        n = len(q.get("options") or [])
        picks = sorted({i for i in picks if 0 <= i < n})
        text = a.get("text")
        if text is not None and not isinstance(text, str):
            return None
        text = (text or "").replace("\0", "").strip()[:MAX_TEXT] or None
        if not q.get("multiSelect") and len(picks) > 1:
            return None
        if not picks and not text:
            return None
        out.append({"picks": picks, "text": text})
    return {"answers": out}


class Remote:
    """One request's line to ekatva, if it's running; harmless if not.

    If ekatva goes away while the request is still unanswered (its service
    restarted, say), the line is made again every 2 seconds and the request
    offered anew, so the phone can still answer it (2026-12-01). Once it's
    answered (or ended) it's never offered again."""

    RETRY = 2.0
    #: How long to keep trying: a request lives 10 minutes.
    GIVE_UP = 11 * 60

    def __init__(self, sock=None):
        self.sock = sock
        self.lock = threading.Lock()
        self.settled = False     # answered or ended: never offered again
        self.closed = False      # closed by the window itself
        self.request = None
        self.path = None

    @property
    def connected(self):
        return self.sock is not None

    @staticmethod
    def _connect(path):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(2)
        s.connect(path or socket_path())
        s.settimeout(None)
        return s

    @classmethod
    def start(cls, request, on_answer, path=None, root=None, parse=None):
        """Connects and sends the request; `on_answer(answer)` is called from
        a background thread for each valid answer (`root`: see
        parse_answer; `parse(line)`: another parser, for a question). Never raises."""
        try:
            s = cls._connect(path)
        except OSError:
            return cls(None)
        r = cls(s)
        r.request, r.path = {"t": "request", "v": 1, **request}, path
        r.send(r.request)
        n = len(request.get("commands") or []) or 1
        parse = parse or (lambda line: parse_answer(line, n, root))
        threading.Thread(target=r._read, args=(on_answer, parse), daemon=True).start()
        return r

    def _read(self, on_answer, parse):
        started = time.monotonic()
        while True:
            self._read_one(self.sock, on_answer, parse)
            # The line went: made again while it's still unanswered.
            while not (self.closed or self.settled):
                if time.monotonic() - started > self.GIVE_UP:
                    return
                time.sleep(self.RETRY)
                if self.closed or self.settled:
                    return
                try:
                    s = self._connect(self.path)
                except OSError:
                    continue
                with self.lock:
                    self.sock = s
                self.send(self.request)
                break
            else:
                return

    def _read_one(self, sock, on_answer, parse):
        buf = b""
        try:
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                buf += chunk
                if len(buf) > MAX_LINE:
                    break
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    answer = parse(line.decode("utf-8", "replace"))
                    if answer:
                        on_answer(answer)
        except (OSError, AttributeError):
            pass
        with self.lock:
            if self.sock is sock:
                self.sock = None
        try:
            sock.close()
        except OSError:
            pass

    def send(self, msg):
        # What the window says once it's answered (or ended) settles it: no new offers.
        if isinstance(msg, dict) and msg.get("t") in ("answered", "done"):
            self.settled = True
        with self.lock:
            s = self.sock
        if not s:
            return
        try:
            with self.lock:
                s.sendall((json.dumps(msg) + "\n").encode())
        except OSError:
            pass

    def close(self):
        self.closed = True
        with self.lock:
            s, self.sock = self.sock, None
        if s:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                s.close()
            except OSError:
                pass
