"""One bounded update. A failed update returns nonzero and preserves old rules."""

import fcntl
import logging
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

import history
from common import Config, setup_logging

LOCK_BUSY = 75


def remaining(deadline):
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise TimeoutError("update time budget exhausted")
    return seconds


def command(args, timeout):
    # subprocess.run also kills its child if SIGTERM raises SystemExit below.
    result = subprocess.run(
        args,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        timeout=timeout,
        check=False,
        text=True,
    )
    if result.returncode:
        raise RuntimeError(f"exit={result.returncode}: {result.stderr.strip()}")


def new_file(directory, suffix):
    fd, name = tempfile.mkstemp(prefix=".adblock-updater-", suffix=suffix, dir=directory)
    os.close(fd)
    return Path(name)


def update(config):
    config.data_dir.mkdir(parents=True, exist_ok=True)
    # Keep the lock file: unlinking it could allow different processes to lock
    # different inodes. flock is released automatically even after a crash.
    with (config.data_dir / ".adblock-updater.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            logging.warning("update already running; retry later")
            history.record(config.state_dir, "update_skipped", config.timezone, reason="lock_busy")
            return LOCK_BUSY
        deadline = time.monotonic() + config.budget
        started = deadline - config.budget
        history.record(
            config.state_dir,
            "update_start",
            config.timezone,
            sources=len(config.urls),
            budget_s=config.budget,
        )
        candidate = new_file(config.data_dir, ".srs")
        backup = None
        try:
            with tempfile.TemporaryDirectory(prefix="adblock-updater-check-") as check_dir:
                for index, url in enumerate(config.urls, 1):
                    try:
                        # Bound curl including DNS, retries and redirects. Divide
                        # time among remaining sources so one source cannot starve
                        # all fallbacks of the overall job budget.
                        allowance = min(
                            config.request_timeout,
                            remaining(deadline) / (len(config.urls) - index + 1),
                        )
                        command(
                            [
                                "curl",
                                "-fsSL",
                                "--connect-timeout",
                                str(config.connect_timeout),
                                "--max-time",
                                str(allowance),
                                "--retry",
                                str(config.curl_retries),
                                "--retry-all-errors",
                                "--retry-max-time",
                                str(allowance),
                                url,
                                "-o",
                                str(candidate),
                            ],
                            allowance,
                        )
                        if not candidate.stat().st_size:
                            raise RuntimeError("download is empty")
                        command(
                            [
                                config.sing_box,
                                "rule-set",
                                "decompile",
                                str(candidate),
                                "-o",
                                str(Path(check_dir) / "rules.json"),
                            ],
                            min(config.validation_timeout, remaining(deadline)),
                        )
                    except (RuntimeError, subprocess.TimeoutExpired) as error:
                        logging.warning("source %s failed: %s", index, error)
                        history.record(
                            config.state_dir,
                            "source_failed",
                            config.timezone,
                            source=history.redact_url(url),
                            attempt=index,
                            reason=str(error),
                        )
                        continue
                    remaining(deadline)
                    if config.rules.exists():
                        backup = new_file(config.data_dir, ".bak")
                        shutil.copyfile(config.rules, backup)
                        shutil.copymode(config.rules, backup)
                        remaining(deadline)
                        os.replace(backup, config.rules.with_suffix(".srs.bak"))
                    # Match the existing shared rules file's permissions.
                    mode = config.rules.stat().st_mode & 0o777 if config.rules.exists() else 0o644
                    candidate.chmod(mode)
                    remaining(deadline)
                    os.replace(candidate, config.rules)
                    size = config.rules.stat().st_size
                    logging.info("update success: source=%s bytes=%s", url, size)
                    history.record(
                        config.state_dir,
                        "update_success",
                        config.timezone,
                        source=history.redact_url(url),
                        bytes=size,
                        attempt=index,
                        elapsed_s=round(time.monotonic() - started, 1),
                    )
                    return 0
            logging.error(
                "all download sources failed; existing rules retained=%s", config.rules.exists()
            )
            history.record(
                config.state_dir,
                "update_failure",
                config.timezone,
                exit_code=1,
                sources_tried=len(config.urls),
                rules_retained=config.rules.exists(),
                elapsed_s=round(time.monotonic() - started, 1),
            )
            return 1
        except SystemExit:
            history.record(
                config.state_dir,
                "update_cancelled",
                config.timezone,
                rules_retained=config.rules.exists(),
                elapsed_s=round(time.monotonic() - started, 1),
            )
            raise
        except (OSError, TimeoutError) as error:
            logging.error(
                "update failed: %s; existing rules retained=%s", error, config.rules.exists()
            )
            history.record(
                config.state_dir,
                "update_failure",
                config.timezone,
                exit_code=1,
                error=str(error),
                rules_retained=config.rules.exists(),
                elapsed_s=round(time.monotonic() - started, 1),
            )
            return 1
        finally:
            candidate.unlink(missing_ok=True)
            if backup is not None:
                backup.unlink(missing_ok=True)


def interrupted(signum, _frame):
    raise SystemExit(128 + signum)


def main():
    setup_logging()
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGINT, interrupted)
    try:
        return update(Config.load())
    except (OSError, ValueError) as error:
        logging.error("configuration or runtime error: %s", error)
        history.record(
            Path(os.environ.get("STATE_DIR", "/state")),
            "configuration_failure",
            datetime.now().astimezone().tzinfo,
            error=str(error),
        )
        return 2


if __name__ == "__main__":
    sys.exit(main())
