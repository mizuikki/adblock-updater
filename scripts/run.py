"""Foreground daily scheduler with monotonic retries and child cancellation."""

import argparse
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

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
            continue
        wait = (
            max(0, retry_at - mono) if retry_at is not None else max(0, daily_at.timestamp() - wall)
        )
        stopped.wait(min(wait, 30))
    logging.info("scheduler stopped")


def main():
    setup_logging()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--once", action="store_true", help="update once and return the real exit status"
    )
    args = parser.parse_args()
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
        if args.once:
            return run_once(config, stopped)
        schedule(config, stopped)
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        logging.error("startup failed: %s", error)
        return 2


if __name__ == "__main__":
    sys.exit(main())
