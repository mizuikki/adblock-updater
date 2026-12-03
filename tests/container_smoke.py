"""Exercise actual image downloads, validation, retries and cancellation."""

import http.server
import json
import os
import subprocess
import tempfile
import threading
import time
from pathlib import Path

IMAGE = os.environ.get("ADBLOCK_TEST_IMAGE", "adblock-updater:local")


def docker(*args, check=True, timeout=30):
    return subprocess.run(
        ["docker", *args], check=check, capture_output=True, text=True, timeout=timeout
    )


def main():
    with tempfile.TemporaryDirectory(prefix="adblock-updater-smoke-") as directory:
        root = Path(directory)
        for kind in ("old", "new"):
            (root / f"{kind}.json").write_text(
                json.dumps({"version": 3, "rules": [{"domain_suffix": [f"{kind}.example"]}]})
            )
            docker(
                "run",
                "--rm",
                "--entrypoint",
                "sing-box",
                "-v",
                f"{root}:/fixture",
                IMAGE,
                "rule-set",
                "compile",
                f"/fixture/{kind}.json",
                "-o",
                f"/fixture/{kind}.srs",
            )
        old, new = (root / "old.srs").read_bytes(), (root / "new.srs").read_bytes()
        recovered = threading.Event()

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                if self.path == "/hang":
                    recovered.wait(12)
                if self.path == "/toggle" and not recovered.is_set():
                    self.send_error(503)
                    return
                body = b"not a rule set" if self.path == "/invalid" else new
                try:
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        server = http.server.ThreadingHTTPServer(("0.0.0.0", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://fixture:{server.server_port}"
        containers = []
        counter = 0

        def start(primary, secondary="", budget=8, once=False):
            nonlocal counter
            counter += 1
            data = root / str(counter)
            data.mkdir()
            (data / "adblocksingbox.srs").write_bytes(old)
            name = f"adblock-updater-smoke-{os.getpid()}-{counter}"
            containers.append(name)
            docker(
                "run",
                "-d",
                "--init",
                "--name",
                name,
                "--add-host",
                "fixture:host-gateway",
                "-v",
                f"{data}:/data",
                "-e",
                f"DOWNLOAD_URL_1={primary}",
                "-e",
                f"DOWNLOAD_URL_2={secondary}",
                "-e",
                "DOWNLOAD_URL_3=",
                "-e",
                "DOWNLOAD_URL_4=",
                "-e",
                "CURL_RETRIES=0",
                "-e",
                "CONNECT_TIMEOUT_SECONDS=1",
                "-e",
                f"UPDATE_BUDGET_SECONDS={budget}",
                "-e",
                "RETRY_DELAYS_SECONDS=1,2",
                IMAGE,
                *(["--once"] if once else []),
            )
            return name, data

        def logs(name):
            result = docker("logs", name)
            return result.stdout + result.stderr

        def wait_for(name, text, timeout=15):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if text in logs(name):
                    return
                time.sleep(0.15)
            raise AssertionError(f"Missing {text!r}:\n{logs(name)}")

        try:
            name, data = start(url + "/invalid", url + "/good", once=True)
            assert docker("wait", name).stdout.strip() == "0", logs(name)
            assert (data / "adblocksingbox.srs").read_bytes() == new
            assert (data / "adblocksingbox.srs.bak").read_bytes() == old
            assert "source 1 failed" in logs(name), logs(name)
            print(
                "PASS real SRS validation, invalid-source fallback, atomic replacement and backup"
            )

            name, data = start("https://adblock-updater-test.invalid/rules.srs", url + "/toggle")
            wait_for(name, "retry in 1s")
            assert any(
                message in logs(name)
                for message in ("Could not resolve host", "Resolving timed out")
            ), logs(name)
            assert (data / "adblocksingbox.srs").read_bytes() == old
            recovered.set()
            wait_for(name, "next daily update=")
            assert (data / "adblocksingbox.srs").read_bytes() == new
            assert (data / "adblocksingbox.srs.bak").read_bytes() == old
            stopped_at = time.monotonic()
            docker("stop", "-t", "5", name)
            assert time.monotonic() - stopped_at < 5
            assert docker("inspect", "-f", "{{.State.ExitCode}}", name).stdout.strip() == "0"
            print(
                "PASS DNS failure keeps rules, automatic retry recovers and daily scheduling resumes"
            )

            recovered.clear()
            started_at = time.monotonic()
            name, data = start(url + "/hang", budget=2, once=True)
            assert docker("wait", name).stdout.strip() == "1", logs(name)
            assert time.monotonic() - started_at < 6, logs(name)
            assert (data / "adblocksingbox.srs").read_bytes() == old
            assert not list(data.glob(".adblock-updater-*"))
            print("PASS total task budget kills stalled curl and preserves old rules")

            name, data = start(url + "/hang")
            deadline = time.monotonic() + 5
            while not list(data.glob(".adblock-updater-*")) and time.monotonic() < deadline:
                time.sleep(0.1)
            manual = docker("exec", name, "python3", "/app/update_rules.py", check=False)
            assert manual.returncode == 75, manual.stderr
            stopped_at = time.monotonic()
            docker("stop", "-t", "5", name)
            assert time.monotonic() - stopped_at < 5
            assert (data / "adblocksingbox.srs").read_bytes() == old
            assert not list(data.glob(".adblock-updater-*"))
            assert docker("inspect", "-f", "{{.State.ExitCode}}", name).stdout.strip() == "0"
            print(
                "PASS concurrent manual update excluded; shutdown cancels active child and cleans temporary files"
            )
        finally:
            recovered.set()
            for name in containers:
                docker("rm", "-f", name, check=False)
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    main()
