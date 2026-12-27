"""
ops.py — runtime helpers shared by the bots: safe shutdown, heartbeat, freeze
watchdog, atomic state files and optional phone alerts.

Nothing here trades. It keeps a bot healthy when it runs unattended, in Docker,
on a NAS or under systemd:

  • Safe shutdown: `docker stop`, systemd or Ctrl+C sets a flag. The bot finishes
    the step it's on (an order is never cut off half-way), saves its state and exits.
  • Heartbeat: each loop writes heartbeat_<name> with the time. healthcheck.py
    reads it, so Docker (and Synology's Container Manager) can show the bot as
    healthy or unhealthy.
  • Freeze watchdog: if the loop stops beating for WATCHDOG_SEC (a hung network
    call, say), the bot exits on purpose so Docker's restart policy starts a fresh
    one. Off by default; docker-compose.yml turns it on.
  • Alerts: if NOTIFY_URL is set (for example a free https://ntfy.sh topic), short
    messages are POSTed there. Failures to send are logged, never raised.
"""
import json
import logging
import os
import signal
import threading
import time
import urllib.request

log = logging.getLogger("ops")


# ── Safe shutdown ───────────────────────────────────────────
class Stopper:
    """Turns SIGTERM / SIGINT into a flag the main loop checks between steps."""

    def __init__(self):
        self._event = threading.Event()
        self.reason = ""

    def install(self) -> "Stopper":
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                signal.signal(sig, self._handle)
            except (ValueError, OSError):   # not on the main thread (tests): skip
                pass
        return self

    def _handle(self, signum, _frame):
        name = signal.Signals(signum).name
        if self._event.is_set():
            log.warning(f"{name} again: still finishing the current step, please wait")
            return
        self.reason = name
        log.warning(f"{name} received: finishing the current step, then stopping safely")
        self._event.set()

    def stop(self, reason: str = "requested"):
        self.reason = reason
        self._event.set()

    @property
    def stopping(self) -> bool:
        return self._event.is_set()

    def wait(self, seconds: float, sleeper=None, beat=None) -> bool:
        """Sleep up to `seconds`, waking early on a stop. Returns True if stopping.
        `sleeper(sec)` replaces time.sleep (the ETF bot passes ib.sleep so IB
        Gateway messages keep flowing). `beat()` is called about every 30 s."""
        end = time.monotonic() + max(0.0, seconds)
        last_beat = 0.0
        while not self.stopping:
            left = end - time.monotonic()
            if left <= 0:
                break
            step = min(1.0, left)
            if sleeper is None:
                self._event.wait(step)
            else:
                sleeper(step)
            if beat is not None and time.monotonic() - last_beat >= 30:
                beat()
                last_beat = time.monotonic()
        return self.stopping


# ── Heartbeat ───────────────────────────────────────────────
def heartbeat_path(name: str) -> str:
    return f"heartbeat_{name}"


def beat(name: str, now: float | None = None) -> None:
    """Record that the bot's loop is alive. Never raises: a full disk must not
    stop a bot from managing its positions."""
    try:
        tmp = f"{heartbeat_path(name)}.tmp"
        with open(tmp, "w") as f:
            f.write(f"{time.time() if now is None else now:.0f}\n")
        os.replace(tmp, heartbeat_path(name))
    except OSError as e:
        log.warning(f"Could not write heartbeat: {e}")


def heartbeat_age(name: str, now: float | None = None) -> float | None:
    """Seconds since the last beat, or None if there's no heartbeat yet."""
    try:
        with open(heartbeat_path(name)) as f:
            then = float(f.read().strip())
    except (OSError, ValueError):
        return None
    return max(0.0, (time.time() if now is None else now) - then)


# ── Freeze watchdog ─────────────────────────────────────────
def watchdog_seconds(default: int = 0) -> int:
    try:
        return max(0, int(os.getenv("WATCHDOG_SEC", str(default))))
    except ValueError:
        return default


def start_watchdog(name: str, max_age: int, exit_fn=os._exit, check_every: float = 30.0):
    """Exit the process if the heartbeat goes stale for max_age seconds.
    Only useful when something restarts the bot (Docker, systemd). 0 = off."""
    if max_age <= 0:
        return None

    def watch():
        started = time.time()
        while True:
            time.sleep(check_every)
            age = heartbeat_age(name)
            if age is None:
                age = time.time() - started
            if age > max_age:
                log.critical(f"🧊 No heartbeat for {age:.0f} s (limit {max_age} s): the bot looks "
                             "frozen. Exiting so it gets restarted.")
                notify(f"{name}: frozen for {age:.0f} s, restarting", title="Bot restarted")
                exit_fn(3)
                return

    t = threading.Thread(target=watch, name=f"watchdog-{name}", daemon=True)
    t.start()
    return t


# ── State files ─────────────────────────────────────────────
def load_json(path: str, default: dict) -> dict:
    """Load a JSON object, filling in missing keys from `default`.
    A missing or corrupt file gives the defaults rather than a crash."""
    data = json.loads(json.dumps(default))
    try:
        with open(path) as f:
            saved = json.load(f)
        if isinstance(saved, dict):
            data.update({k: v for k, v in saved.items() if k in default})
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as e:
        log.error(f"{path} is unreadable ({e}); starting from defaults. "
                  "Run reconcile.py to compare with the broker.")
    return data


def save_json(path: str, data: dict) -> None:
    """Atomic write: a crash mid-write can't leave a half-written file."""
    tmp = f"{path}.tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2, default=str)
    os.replace(tmp, path)


# ── Alerts ──────────────────────────────────────────────────
def notify(text: str, title: str = "Trading bot", url: str | None = None,
           opener=urllib.request.urlopen) -> bool:
    """POST a short message to NOTIFY_URL (ntfy.sh-compatible). Returns True if sent."""
    url = (url if url is not None else os.getenv("NOTIFY_URL", "")).strip()
    if not url:
        return False
    try:
        req = urllib.request.Request(url, data=text.encode("utf-8"), method="POST",
                                     headers={"Title": title.encode("ascii", "ignore").decode()})
        with opener(req, timeout=10):
            pass
        return True
    except Exception as e:   # an alert must never take a bot down
        log.warning(f"Could not send alert to NOTIFY_URL: {e}")
        return False
