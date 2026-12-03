"""Test actual build overrides with an isolated HTTP archive fixture."""

import http.server
import io
import json
import os
import subprocess
import tarfile
import tempfile
import threading
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

PROJECT = Path(__file__).resolve().parents[1]


def docker(*args, timeout=120, env=None, check=True):
    result = subprocess.run(
        ["docker", *args], cwd=PROJECT, env=env, capture_output=True, text=True, timeout=timeout
    )
    if result.returncode and check:
        raise RuntimeError(result.stdout + result.stderr)
    return result.stdout


def main():
    # Confirm Compose's distinction between an unset and an explicitly empty
    # source, including overrides supplied through the user's .env file.
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("DOWNLOAD_URL_")
        and key
        not in (
            "APK_MIRROR",
            "SING_BOX_RELEASE_BASE_URL",
            "SING_BOX_RELEASES_API_URL",
            "SING_BOX_DOWNLOAD_URL",
            "COMPOSE_FILE",
        )
    }
    with tempfile.TemporaryDirectory(prefix="adblock-updater-build-sources-") as directory:
        settings = Path(directory) / "settings.env"
        settings.write_text("")

        def compose():
            return json.loads(
                docker(
                    "compose",
                    "--env-file",
                    str(settings),
                    "-f",
                    "compose.yaml",
                    "config",
                    "--format",
                    "json",
                    env=environment,
                )
            )["services"]["adblock-updater"]

        service = compose()
        assert all(service["environment"].get(f"DOWNLOAD_URL_{i}") is None for i in range(1, 5))
        assert service["build"]["args"]["APK_MIRROR"] == ""
        assert service["build"]["args"]["ALPINE_VERSION"] == "3.24"
        assert service["build"]["args"]["SING_BOX_VERSION"] == "1.14"
        project_name = f"adblock-updater-config-test-{os.getpid()}"
        (Path(directory) / "state").mkdir()
        isolated = dict(
            environment,
            DATA_PATH=directory,
            STATE_PATH=str(Path(directory) / "state"),
            UPDATER_NETWORK=project_name,
            UPDATER_NETWORK_EXTERNAL="false",
        )
        compose_args = (
            "compose",
            "-p",
            project_name,
            "--env-file",
            str(settings),
            "-f",
            "compose.yaml",
        )
        try:
            unconfigured = subprocess.run(
                ["docker", *compose_args, "run", "--rm", "--no-deps", "adblock-updater", "--once"],
                cwd=PROJECT,
                env=isolated,
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            assert unconfigured.returncode == 2, unconfigured.stdout + unconfigured.stderr
            assert "Configure at least one DOWNLOAD_URL_1" in unconfigured.stderr
            assert not (Path(directory) / "adblocksingbox.srs").exists()
            settings.write_text("DOWNLOAD_URL_1=https://rules.example.com/primary.srs\n")
            output = docker(
                *compose_args,
                "run",
                "--rm",
                "--no-deps",
                "--entrypoint",
                "python3",
                "adblock-updater",
                "-c",
                "import json; from common import Config; print(json.dumps(Config.load().urls))",
                env=isolated,
            )
            assert json.loads(output) == ["https://rules.example.com/primary.srs"]
        finally:
            docker(*compose_args, "down", env=isolated, check=False)
        settings.write_text(
            "DOWNLOAD_URL_1=\nDOWNLOAD_URL_2=https://rules.example.com/custom.srs\n"
            "SING_BOX_RELEASE_BASE_URL=https://releases.example.com/custom\n"
            "SING_BOX_RELEASES_API_URL=https://releases.example.com/api\n"
            "SING_BOX_DOWNLOAD_URL=https://releases.example.com/archive.tar.gz\n"
        )
        service = compose()
        assert service["environment"]["DOWNLOAD_URL_1"] == ""
        assert service["environment"]["DOWNLOAD_URL_2"] == "https://rules.example.com/custom.srs"
        assert (
            service["build"]["args"]["SING_BOX_RELEASE_BASE_URL"]
            == "https://releases.example.com/custom"
        )
        assert (
            service["build"]["args"]["SING_BOX_DOWNLOAD_URL"]
            == "https://releases.example.com/archive.tar.gz"
        )
        assert (
            service["build"]["args"]["SING_BOX_RELEASES_API_URL"]
            == "https://releases.example.com/api"
        )
        print("PASS Compose forwards user overrides and preserves unset versus empty sources")

    binary = b"#!/bin/sh\nprintf 'build source fixture\\n'\n"
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        entry = tarfile.TarInfo("sing-box-fixture/sing-box")
        entry.size, entry.mode = len(binary), 0o755
        archive.addfile(entry, io.BytesIO(binary))
    payload = buffer.getvalue()
    requests = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            requests.append(self.path)
            parsed = urlsplit(self.path)
            body = payload
            if parsed.path == "/api/releases":
                page = parse_qs(parsed.query)["page"][0]
                if page == "1":
                    releases = [
                        {"tag_name": "v1.14.9"},
                        {"tag_name": "v1.15.0"},
                        {"tag_name": "v1.14.99", "prerelease": True},
                        {"tag_name": "v1.14.100", "draft": True},
                    ]
                    releases += [{"tag_name": "v1.13.0"}] * (100 - len(releases))
                else:
                    releases = [{"tag_name": "v1.14.10"}]
                body = json.dumps(releases).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.server.ThreadingHTTPServer(("0.0.0.0", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://fixture:{server.server_port}"
    images = []

    def build(name, target, *args):
        tag = f"adblock-updater-source-test-{os.getpid()}:{name}"
        images.append(tag)
        docker(
            "build", "--target", target, "--add-host", "fixture:host-gateway", "-t", tag, *args, "."
        )
        return tag

    try:
        tag = build(
            "repositories", "base", "--build-arg", "APK_MIRROR=https://packages.example.com/alpine/"
        )
        repositories = docker(
            "run", "--rm", "--network", "none", "--entrypoint", "cat", tag, "/etc/apk/repositories"
        ).splitlines()
        branch = (
            docker(
                "run",
                "--rm",
                "--network",
                "none",
                "--entrypoint",
                "cat",
                tag,
                "/etc/alpine-release",
            )
            .strip()
            .rsplit(".", 1)[0]
        )
        assert repositories == [
            f"https://packages.example.com/alpine/v{branch}/{part}"
            for part in ("main", "community")
        ]
        print("PASS custom Alpine base URL keeps repositories on the image's release branch")

        tag = build(
            "release-prefix",
            "download",
            "--build-arg",
            "SING_BOX_VERSION=9.9.9",
            "--build-arg",
            "TARGETARCH=amd64",
            "--build-arg",
            "SING_BOX_RELEASES_API_URL=https://unused.invalid/api",
            "--build-arg",
            f"SING_BOX_RELEASE_BASE_URL={url}/custom-releases/",
        )
        assert requests == ["/custom-releases/v9.9.9/sing-box-9.9.9-linux-amd64-musl.tar.gz"], (
            requests
        )
        assert (
            docker(
                "run",
                "--rm",
                "--network",
                "none",
                "--entrypoint",
                "cat",
                tag,
                "/tmp/sing-box/sing-box",
            )
            == binary.decode()
        )
        print(
            "PASS custom sing-box release base constructs and downloads the versioned architecture URL"
        )

        requests.clear()
        tag = build(
            "version-series",
            "download",
            "--build-arg",
            "SING_BOX_VERSION=1.14",
            "--build-arg",
            "TARGETARCH=amd64",
            "--build-arg",
            f"SING_BOX_RELEASES_API_URL={url}/api/releases?channel=stable",
            "--build-arg",
            f"SING_BOX_RELEASE_BASE_URL={url}/custom-releases",
        )
        assert [urlsplit(request).path for request in requests] == [
            "/api/releases",
            "/api/releases",
            "/custom-releases/v1.14.10/sing-box-1.14.10-linux-amd64-musl.tar.gz",
        ], requests
        assert [parse_qs(urlsplit(request).query)["page"] for request in requests[:2]] == [
            ["1"],
            ["2"],
        ]
        assert (
            docker(
                "run",
                "--rm",
                "--network",
                "none",
                "--entrypoint",
                "cat",
                tag,
                "/tmp/sing-box/sing-box",
            )
            == binary.decode()
        )
        print(
            "PASS series resolution scans API pages, excludes prereleases and selects patch 10 over 9"
        )

        requests.clear()
        tag = build(
            "full-url",
            "download",
            "--build-arg",
            "SING_BOX_RELEASE_BASE_URL=https://unused.invalid/releases",
            "--build-arg",
            "SING_BOX_RELEASES_API_URL=https://unused.invalid/api",
            "--build-arg",
            f"SING_BOX_DOWNLOAD_URL={url}/arbitrary/archive.tar.gz",
        )
        assert requests == ["/arbitrary/archive.tar.gz"], requests
        assert (
            docker(
                "run",
                "--rm",
                "--network",
                "none",
                "--entrypoint",
                "cat",
                tag,
                "/tmp/sing-box/sing-box",
            )
            == binary.decode()
        )
        print("PASS complete sing-box archive URL takes precedence over the release base")
    finally:
        server.shutdown()
        server.server_close()
        for tag in images:
            docker("image", "rm", tag, check=False)


if __name__ == "__main__":
    main()
