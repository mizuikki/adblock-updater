"""Foreground daily scheduler with monotonic retries and child cancellation."""

import argparse
import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import history
from common import Config, setup_logging


def next_daily(now, update_time):
    scheduled = datetime.combine(now.date(), update_time, tzinfo=now.tzinfo)
    if scheduled <= now:
        scheduled = datetime.combine(now.date() + timedelta(days=1), update_time, tzinfo=now.tzinfo)
    return scheduled


def retry_delay(delays, failures):
    return delays[min(failures - 1, len(delays) - 1)]


def stop_child(child):
    if child.poll() is None:
        try:
            os.killpg(child.pid, signal.SIGTERM)
        except ProcessLookupError:
            child.wait()
            return
        try:
            child.wait(timeout=2)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            child.wait()


def run_once(config, stopped):
    child = subprocess.Popen(
        [sys.executable, str(Path(__file__).with_name("update_rules.py"))], start_new_session=True
    )
    deadline = time.monotonic() + config.budget + 5
    try:
        while child.poll() is None:
            if stopped.is_set():
                return 143
            if time.monotonic() >= deadline:
                logging.error("update process exceeded total time budget")
                return 1
            stopped.wait(0.2)
        return child.returncode
    finally:
        stop_child(child)


def schedule(config, stopped):
    failures = 0
    retry_at = time.monotonic()  # startup update, even when old rules exist
    daily_at = next_daily(datetime.now(config.timezone), config.update_time)
    previous_wall = time.time()
    previous_mono = time.monotonic()
    while not stopped.is_set():
        now = datetime.now(config.timezone)
        mono = time.monotonic()
        wall = time.time()
        # A host can synchronize its clock after boot. Recompute the daily
        # schedule after a clock jump; retry intervals remain monotonic.
        if abs((wall - previous_wall) - (mono - previous_mono)) > 60:
            daily_at = next_daily(now, config.update_time)
            logging.info("clock changed; next daily update=%s", daily_at.isoformat())
            history.record(
                config.state_dir,
                "clock_change",
                config.timezone,
                next_update=daily_at.isoformat(timespec="seconds"),
            )
        previous_wall, previous_mono = wall, mono
        due = mono >= retry_at if retry_at is not None else now >= daily_at
        if due:
            status = run_once(config, stopped)
            if stopped.is_set():
                break
            if status == 0:
                failures = 0
                retry_at = None
                daily_at = next_daily(datetime.now(config.timezone), config.update_time)
                logging.info("next daily update=%s", daily_at.isoformat())
            else:
                failures += 1
                delay = retry_delay(config.retry_delays, failures)
                retry_at = time.monotonic() + delay
                logging.warning(
                    "update exit=%s; retry in %ss (failure %s)", status, delay, failures
                )
                history.record(
                    config.state_dir,
                    "retry_scheduled",
                    config.timezone,
                    exit_code=status,
                    failures=failures,
                    delay_s=delay,
                )
            continue
        wait = (
            max(0, retry_at - mono) if retry_at is not None else max(0, daily_at.timestamp() - wall)
        )
        stopped.wait(min(wait, 30))
    logging.info("scheduler stopped")
    history.record(config.state_dir, "scheduler_stopped", config.timezone)


def format_bytes(size):
    if size >= 1024 * 1024:
        return f"{size / 1024 / 1024:.1f} MB"
    if size >= 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size} B"


def format_timestamp(value, timezone):
    if value is None:
        return "-"
    try:
        return datetime.fromtimestamp(value, timezone).strftime("%Y-%m-%d %H:%M:%S %Z")
    except (OSError, OverflowError, ValueError):
        return "-"


def report_status(as_json):
    state_dir = Path(os.environ.get("STATE_DIR", "/state"))
    rules = Path(os.environ.get("DATA_DIR", "/data")) / "adblocksingbox.srs"
    info = history.summary(state_dir, rules)
    timezone = datetime.now().astimezone().tzinfo
    next_update = None
    try:
        config = Config.load()
    except (OSError, ValueError):
        pass
    else:
        timezone = config.timezone
        next_update = next_daily(datetime.now(timezone), config.update_time).isoformat(
            timespec="seconds"
        )
    info["next_update"] = next_update
    attempt = info["last_attempt"]
    if attempt is None:
        code = 2
    elif attempt["event"] == "update_success":
        code = 0
    else:
        code = 1
    if as_json:
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return code
    rules_info = info["rules"]
    if rules_info["exists"]:
        print(
            f"rules       : {rules_info['path']} {format_bytes(rules_info['bytes'])} "
            f"mtime={format_timestamp(rules_info['mtime'], timezone)}"
        )
    else:
        print(f"rules       : {rules_info['path']} (missing)")
    if attempt is None:
        print("last attempt: none")
    else:
        exit_code = attempt.get("exit_code")
        suffix = f" exit_code={exit_code}" if exit_code is not None else ""
        print(f"last attempt: {attempt['event']} at {attempt.get('ts')}{suffix}")
    success = info["last_success"]
    if success is None:
        print("last success: none")
    else:
        print(
            f"last success: {success.get('ts')} source={success.get('source')} "
            f"bytes={success.get('bytes')} duration={success.get('elapsed_s')}s"
        )
    print(f"next update : {next_update or 'unknown'}")
    counts = info["history"]
    print(f"history     : {counts['events']} events since {counts['since'] or 'never'}")
    return code


def main():
    setup_logging()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--once", action="store_true", help="update once and return the real exit status"
    )
    parser.add_argument(
        "--status", action="store_true", help="print recorded execution history and exit"
    )
    parser.add_argument("--json", action="store_true", help="print --status output as JSON")
    args = parser.parse_args()
    if args.status:
        return report_status(args.json)
    if args.json:
        parser.error("--json requires --status")
    stopped = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopped.set())
    signal.signal(signal.SIGINT, lambda *_: stopped.set())
    try:
        config = Config.load()
        # Fail clearly on a broken image, rather than treating it as a network error.
        subprocess.run([config.sing_box, "version"], check=True, timeout=5)
        logging.info(
            "scheduler started: timezone=%s daily=%s budget=%ss",
            config.timezone,
            config.update_time.strftime("%H:%M"),
            config.budget,
        )
        history.record(
            config.state_dir,
            "startup",
            config.timezone,
            timezone=str(config.timezone),
            schedule=config.update_time.strftime("%H:%M"),
            sources=len(config.urls),
            budget_s=config.budget,
        )
        if args.once:
            return run_once(config, stopped)
        schedule(config, stopped)
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        logging.error("startup failed: %s", error)
        history.record(
            Path(os.environ.get("STATE_DIR", "/state")),
            "startup_failure",
            datetime.now().astimezone().tzinfo,
            error=str(error),
        )
        return 2


if __name__ == "__main__":
    sys.exit(main())
