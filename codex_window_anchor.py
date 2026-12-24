#!/usr/bin/env python3
"""Automatically anchor ChatGPT Plus/Codex five-hour windows.

Safety defaults:
- Without --enable-ping this script is read-only/dry-run and never calls a model.
- It reads quota through the official Codex app-server protocol.
- It pings only when the five-hour window appears fresh/unanchored.
- It uses GPT-6 Luna at low reasoning effort, the cheapest available model.
- Weekly allowance blocks a ping only when its remaining allowance is exactly 0%.
"""

from __future__ import annotations

import argparse
import json
import os
import select
import signal
import subprocess
import time
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
EMPTY_DIR = BASE_DIR / "empty"
STATE_PATH = BASE_DIR / "state.json"
LOG_PATH = BASE_DIR / "window_ping.log"
LOCK_PATH = BASE_DIR / "window_ping.lock"
TIMEZONE = datetime.now().astimezone().tzinfo

MODEL = "gpt-6-luna"
REASONING_EFFORT = "low"
POLL_SECONDS = 60
MAX_SLEEP_SECONDS = 15 * 60
FRESH_WINDOW_MIN_SECONDS = 4 * 60 * 60 + 59 * 60
MIN_PING_INTERVAL_SECONDS = 4 * 60 * 60 + 50 * 60
FAILURE_COOLDOWN_SECONDS = 30 * 60
MAX_CONSECUTIVE_FAILURES = 2
FAILURE_RESET_SECONDS = 24 * 60 * 60
VERIFY_AFTER_SECONDS = 65

# Continuous by default; override with --active-start/--active-end.
ACTIVE_START_HOUR = 0
ACTIVE_END_HOUR = 24

STOP = False


def now_local() -> datetime:
    return datetime.now(TIMEZONE)


def log(message: str) -> None:
    line = f"[{now_local():%Y-%m-%d %H:%M:%S %Z}] {message}"
    print(line, flush=True)
    try:
        if LOG_PATH.exists() and LOG_PATH.stat().st_size > 1024 * 1024:
            LOG_PATH.replace(LOG_PATH.with_suffix(".log.1"))
    except Exception:
        pass
    with LOG_PATH.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def load_state() -> dict:
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_state(state: dict) -> None:
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STATE_PATH)


class AppServer:
    def __init__(self) -> None:
        self.proc = subprocess.Popen(
            ["codex", "app-server", "--listen", "stdio://"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1,
        )
        self.next_id = 1
        try:
            self._request(
                "initialize",
                {
                    "clientInfo": {
                        "name": "codex-window-anchor",
                        "title": "Codex Window Anchor",
                        "version": "1.0",
                    }
                },
            )
            self._send({"method": "initialized", "params": {}})
        except Exception:
            self.close()
            raise

    def _send(self, obj: dict) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(obj, separators=(",", ":")) + "\n")
        self.proc.stdin.flush()

    def _request(self, method: str, params: dict | None = None, timeout: int = 20) -> dict:
        request_id = self.next_id
        self.next_id += 1
        payload: dict = {"id": request_id, "method": method}
        if params is not None:
            payload["params"] = params
        self._send(payload)

        assert self.proc.stdout is not None
        deadline = time.time() + timeout
        while time.time() < deadline:
            ready, _, _ = select.select(
                [self.proc.stdout], [], [], max(0, deadline - time.time())
            )
            if not ready:
                break
            line = self.proc.stdout.readline()
            if not line:
                break
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if obj.get("id") != request_id:
                continue
            if "error" in obj:
                raise RuntimeError(f"{method} failed: {obj['error']}")
            return obj.get("result", {})
        raise TimeoutError(f"Timed out waiting for {method}")

    def rate_limits(self) -> dict:
        try:
            result = self._request(
                "account/rateLimits/read",
                {"excludeResetCreditDetails": True},
            )
        except Exception:
            # Older app-server versions may not accept params.
            result = self._request("account/rateLimits/read")
        snapshot = result.get("rateLimits") or {}
        return snapshot

    def close(self) -> None:
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
        except Exception:
            pass
        try:
            self.proc.terminate()
            self.proc.wait(timeout=3)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass


def find_window(snapshot: dict, duration_mins: int) -> dict | None:
    for key in ("primary", "secondary"):
        window = snapshot.get(key)
        if isinstance(window, dict) and window.get("windowDurationMins") == duration_mins:
            return window
    return None


def as_int(value, default: int) -> int:
    try:
        if value is None:
            return default
        return int(float(value))
    except (TypeError, ValueError):
        return default


def in_active_hours() -> bool:
    hour = now_local().hour
    if ACTIVE_START_HOUR <= ACTIVE_END_HOUR:
        return ACTIVE_START_HOUR <= hour < ACTIVE_END_HOUR
    return hour >= ACTIVE_START_HOUR or hour < ACTIVE_END_HOUR


def send_ping() -> subprocess.CompletedProcess[str]:
    EMPTY_DIR.mkdir(parents=True, exist_ok=True)
    command = [
        "codex",
        "exec",
        "--ephemeral",
        "--skip-git-repo-check",
        "--ignore-user-config",
        "--ignore-rules",
        "-C",
        str(EMPTY_DIR),
        "-s",
        "read-only",
        "-m",
        MODEL,
        "-c",
        f'model_reasoning_effort="{REASONING_EFFORT}"',
        "--color",
        "never",
        "Reply exactly OK. Do not use tools.",
    ]
    return subprocess.run(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=180,
        check=False,
    )


def check_once(enable_ping: bool) -> tuple[str, int]:
    server = AppServer()
    try:
        snapshot = server.rate_limits()
    finally:
        server.close()

    primary = find_window(snapshot, 300)
    secondary = find_window(snapshot, 10080)
    if not primary:
        raise RuntimeError(f"Unexpected rate-limit snapshot: {snapshot}")

    now = int(time.time())
    primary_used = as_int(primary.get("usedPercent"), 100)
    primary_resets_at = as_int(primary.get("resetsAt"), 0)
    weekly_remaining = None
    if secondary:
        weekly_used = as_int(secondary.get("usedPercent"), 100)
        weekly_remaining = max(0, 100 - weekly_used)
        weekly_status = f"weekly used={weekly_used}% remaining={weekly_remaining}%"
    else:
        weekly_status = "weekly unknown"
    seconds_to_reset = primary_resets_at - now

    status = f"5h used={primary_used}% reset_in={seconds_to_reset}s; {weekly_status}"

    if not in_active_hours():
        return f"skip outside active hours; {status}", MAX_SLEEP_SECONDS
    if weekly_remaining == 0:
        return f"skip weekly allowance exhausted; {status}", MAX_SLEEP_SECONDS
    if primary_used > 0:
        sleep = min(MAX_SLEEP_SECONDS, max(POLL_SECONDS, seconds_to_reset + 65))
        return f"skip active 5h window; {status}", sleep
    if seconds_to_reset < FRESH_WINDOW_MIN_SECONDS:
        sleep = min(MAX_SLEEP_SECONDS, max(POLL_SECONDS, seconds_to_reset + 65))
        return f"skip already anchored 5h window; {status}", sleep

    state = load_state()
    last_ping_at = as_int(state.get("last_ping_at"), 0)
    if now - last_ping_at < MIN_PING_INTERVAL_SECONDS:
        return f"skip ping interval guard; {status}", MAX_SLEEP_SECONDS

    last_failure_at = as_int(state.get("last_failure_at"), 0)
    consecutive_failures = as_int(state.get("consecutive_failures"), 0)
    if now - last_failure_at >= FAILURE_RESET_SECONDS:
        consecutive_failures = 0
    if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
        return f"skip failure limit reached; {status}", MAX_SLEEP_SECONDS
    if now - last_failure_at < FAILURE_COOLDOWN_SECONDS:
        return f"skip failure cooldown; {status}", FAILURE_COOLDOWN_SECONDS

    if not enable_ping:
        return f"dry-run would ping with {MODEL}/{REASONING_EFFORT}; {status}", POLL_SECONDS

    log(f"Pinging fresh 5h window with {MODEL}/{REASONING_EFFORT}; {status}")
    ping_started_at = time.time()
    try:
        result = send_ping()
    except Exception as exc:
        state.update(
            {
                "last_failure_at": now,
                "consecutive_failures": consecutive_failures + 1,
                "last_error": repr(exc),
            }
        )
        save_state(state)
        raise

    if result.returncode != 0:
        state.update(
            {
                "last_failure_at": now,
                "consecutive_failures": consecutive_failures + 1,
                "last_error": result.stdout[-2000:],
            }
        )
        save_state(state)
        raise RuntimeError(f"Ping failed with exit code {result.returncode}: {result.stdout[-1000:]}")

    # Verify the request actually anchored the window. An unanchored window
    # keeps reporting roughly now+5h; an anchored reset time stays fixed.
    verify_wait = max(0, VERIFY_AFTER_SECONDS - (time.time() - ping_started_at))
    if verify_wait:
        time.sleep(verify_wait)
    verified = None
    try:
        verify_server = AppServer()
        try:
            verify_snapshot = verify_server.rate_limits()
        finally:
            verify_server.close()
        verify_primary = find_window(verify_snapshot, 300)
        if verify_primary:
            verify_used = as_int(verify_primary.get("usedPercent"), 0)
            verify_reset_in = as_int(verify_primary.get("resetsAt"), 0) - int(time.time())
            verified = verify_used > 0 or verify_reset_in <= FRESH_WINDOW_MIN_SECONDS
    except Exception as exc:
        log(f"Ping verification unavailable: {exc!r}")

    if verified is False:
        state.update(
            {
                "last_failure_at": int(time.time()),
                "consecutive_failures": consecutive_failures + 1,
                "last_error": "ping completed but window did not anchor",
            }
        )
        save_state(state)
        raise RuntimeError("Ping completed but window did not anchor")

    state.update(
        {
            "last_ping_at": now,
            "last_ping_model": MODEL,
            "last_ping_reasoning_effort": REASONING_EFFORT,
            "consecutive_failures": 0,
            "last_error": None,
        }
    )
    save_state(state)
    verify_text = "verified" if verified else "verification unknown"
    return (
        f"ping succeeded ({verify_text}); {status}; "
        f"output={result.stdout.strip()[-200:]}"
    ), MAX_SLEEP_SECONDS


def handle_signal(signum, frame) -> None:  # noqa: ANN001
    global STOP
    STOP = True


def acquire_single_instance_lock():
    """Return a lock handle, or None when another instance is running."""
    handle = LOCK_PATH.open("a+", encoding="utf-8")
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def main() -> int:
    global MODEL, REASONING_EFFORT, ACTIVE_START_HOUR, ACTIVE_END_HOUR
    parser = argparse.ArgumentParser(description="Anchor Codex five-hour windows")
    parser.add_argument(
        "--enable-ping",
        action="store_true",
        help="Actually send the Luna ping. Without this flag, dry-run only.",
    )
    parser.add_argument("--once", action="store_true", help="Check once and exit")
    parser.add_argument("--model", default=MODEL, help=f"Model for the ping (default: {MODEL})")
    parser.add_argument(
        "--effort",
        default=REASONING_EFFORT,
        help=f"Reasoning effort for the ping (default: {REASONING_EFFORT})",
    )
    parser.add_argument("--active-start", type=int, default=ACTIVE_START_HOUR, help="Active start hour, 0-23")
    parser.add_argument("--active-end", type=int, default=ACTIVE_END_HOUR, help="Active end hour, 1-24")
    args = parser.parse_args()

    MODEL = args.model
    REASONING_EFFORT = args.effort
    ACTIVE_START_HOUR = args.active_start
    ACTIVE_END_HOUR = args.active_end
    if not (0 <= ACTIVE_START_HOUR <= 23 and 1 <= ACTIVE_END_HOUR <= 24):
        parser.error("--active-start must be 0-23 and --active-end must be 1-24")

    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)

    lock_handle = acquire_single_instance_lock()
    if lock_handle is None:
        log("Another codex-window-anchor instance is already running; exiting")
        return 1

    log(
        "Starting window ping "
        f"({'enabled' if args.enable_ping else 'dry-run'}; "
        f"model={MODEL}; effort={REASONING_EFFORT}; weekly_guard=zero-only)"
    )

    while not STOP:
        sleep_seconds = MAX_SLEEP_SECONDS
        try:
            message, sleep_seconds = check_once(args.enable_ping)
            log(f"{message}; next_check_in={sleep_seconds}s")
        except Exception as exc:
            log(f"ERROR: {exc!r}; next_check_in={sleep_seconds}s")
        if args.once:
            break
        for _ in range(sleep_seconds):
            if STOP:
                break
            time.sleep(1)

    log("Stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
