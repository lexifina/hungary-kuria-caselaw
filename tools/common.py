"""Shared bits for the Hungarian case-law runners: work folder, progress log, a polite HTTP client.

Rules kept here: never get round a CAPTCHA, WAF, login, 403 or 429. A 429 or 5xx makes every thread of the runner
wait (back-off doubles up to 15 minutes); a 403, a login redirect or a challenge page writes STOP-<host> and ends it.
"""
from __future__ import annotations

import ctypes
import json
import os
import random
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

# Loading the brotli native extension hangs in a no-window process on this machine (application control); urllib3
# treats a None module as absent.
sys.modules.setdefault('brotli', None)
sys.modules.setdefault('brotlicffi', None)
import requests  # noqa: E402

WORK = Path(os.environ.get('HU_CASELAW_WORK', Path.home() / 'Documents' / 'hungary-caselaw-work'))
UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36'

# No visible console windows from a console-less runner (see memory: detached-no-console-windows).
if os.name == 'nt' and ctypes.windll.kernel32.GetConsoleWindow() == 0:
    _orig = subprocess.Popen.__init__

    def _init(self, *a, **k):
        fl = k.get('creationflags', 0)
        if not fl & 0x18:
            k['creationflags'] = fl | 0x08000000
        _orig(self, *a, **k)
    subprocess.Popen.__init__ = _init


class Stop(Exception):
    pass


def now() -> str:
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


class Log:
    def __init__(self, lane: str):
        self.dir = WORK / lane
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / 'progress.log'
        self.lock = threading.Lock()

    def __call__(self, msg: str):
        line = f'{now()} {msg}'
        with self.lock:
            with open(self.path, 'a', encoding='utf-8') as f:
                f.write(line + '\n')
        try:
            print(line, flush=True)
        except Exception:
            pass


class Client:
    """Up to `inflight` threads share one back-off clock."""

    def __init__(self, host: str, log: Log):
        self.host, self.log = host, log
        self.lock = threading.Lock()
        self.resume_at = 0.0
        self.backoff = 0.0
        self.local = threading.local()
        self.stop_file = WORK / f'STOP-{host}'
        self.requests = 0

    def session(self) -> requests.Session:
        s = getattr(self.local, 's', None)
        if s is None:
            s = requests.Session()
            s.headers['User-Agent'] = UA
            s.headers['Accept-Language'] = 'hu-HU,hu;q=0.9,en;q=0.5'
            self.local.s = s
        return s

    def _wait(self):
        while True:
            if self.stop_file.exists():
                raise Stop(self.stop_file.read_text(encoding='utf-8', errors='replace')[:300])
            with self.lock:
                d = self.resume_at - time.time()
            if d <= 0:
                return
            time.sleep(min(d, 5))

    def _penalise(self, why: str):
        with self.lock:
            self.backoff = min(900.0, max(30.0, self.backoff * 2))
            self.resume_at = max(self.resume_at, time.time() + self.backoff + random.random() * 5)
            self.log(f'back-off {self.backoff:.0f}s on {self.host}: {why}')

    def _ok(self):
        if self.backoff:
            with self.lock:
                self.backoff = max(0.0, self.backoff / 2 if self.backoff > 30 else 0.0)

    def stop(self, why: str):
        self.stop_file.write_text(f'{now()} {why}\n', encoding='utf-8')
        self.log(f'STOP {self.host}: {why}')
        raise Stop(why)

    def request(self, method: str, url: str, *, tries: int = 8, **kw) -> requests.Response:
        kw.setdefault('timeout', 120)
        for attempt in range(tries):
            self._wait()
            try:
                r = self.session().request(method, url, allow_redirects=False, **kw)
            except requests.RequestException as e:
                self._penalise(f'{type(e).__name__} {url[:120]}')
                continue
            with self.lock:
                self.requests += 1
            if r.status_code in (301, 302, 303, 307, 308):
                loc = r.headers.get('location', '')
                if any(x in loc.lower() for x in ('login', 'bejelentkez', 'account', 'saml', 'captcha')):
                    self.stop(f'redirect to {loc[:200]} from {url[:200]}')
                return r
            if r.status_code == 403:
                self.stop(f'403 on {url[:200]}')
            if r.status_code == 429 or r.status_code >= 500:
                self._penalise(f'HTTP {r.status_code} {url[:120]}')
                continue
            body = r.content[:4000].lower()
            if b'captcha' in body and b'g-recaptcha' in body or b'cf-chl' in body or b'just a moment' in body:
                self.stop(f'challenge page on {url[:200]}')
            self._ok()
            return r
        raise RuntimeError(f'gave up after {tries} tries: {url[:200]}')


def jdump(o) -> str:
    return json.dumps(o, ensure_ascii=False, separators=(',', ':'))


def exit_if_running(lane: str, log: Log):
    """One runner per lane: a pid file with a live pid ends the new one."""
    pf = WORK / lane / 'runner.pid'
    if pf.exists():
        try:
            pid = int(pf.read_text().split()[0])
            out = subprocess.run(['tasklist', '/FI', f'PID eq {pid}', '/NH'], capture_output=True, text=True).stdout
            if str(pid) in out and 'python' in out.lower() and pid != os.getpid():
                log(f'another runner {pid} is live; exiting')
                sys.exit(0)
        except ValueError:
            pass
    pf.write_text(f'{os.getpid()} {" ".join(sys.argv)}\n')
