"""Resolve an exact stable version or the latest patch in a series at build time."""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

VERSION = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:\.(0|[1-9][0-9]*))?$")
PAGE_SIZE = 100
MAX_PAGES = 50
API_BUDGET_SECONDS = 180


def version_parts(value):
    match = VERSION.fullmatch(value.removeprefix("v"))
    if not match:
        raise ValueError(
            "SING_BOX_VERSION must be a stable major.minor or major.minor.patch version"
        )
    return tuple(int(part) for part in match.groups() if part is not None)


def page_url(api_url, page):
    parsed = urlsplit(api_url)
    if parsed.scheme not in ("https", "http") or not parsed.netloc:
        raise ValueError("SING_BOX_TAGS_API_URL must be an HTTP(S) tags-list URL")
    query = [
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if key not in ("page", "per_page")
    ]
    query.extend((("per_page", str(PAGE_SIZE)), ("page", str(page))))
    return urlunsplit(parsed._replace(query=urlencode(query)))


def fetch_page(api_url, page, timeout):
    result = subprocess.run(
        [
            "curl",
            "-fsSL",
            "--compressed",
            "--connect-timeout",
            "10",
            "--max-time",
            str(timeout),
            "--retry",
            "2",
            "--retry-all-errors",
            "--retry-max-time",
            str(timeout),
            page_url(api_url, page),
        ],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(f"tags API request failed: {result.stderr.strip()}")
    try:
        tags = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise ValueError("tags API did not return valid JSON") from error
    if not isinstance(tags, list) or any(not isinstance(item, dict) for item in tags):
        raise ValueError("tags API must return a JSON list of tag objects")
    return tags


def resolve_version(requested, api_url):
    series = version_parts(requested)
    if len(series) == 3:
        return ".".join(map(str, series))
    deadline = time.monotonic() + API_BUDGET_SECONDS
    newest = None
    for page in range(1, MAX_PAGES + 1):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("tags API lookup exceeded its time budget")
        tags = fetch_page(api_url, page, min(30, remaining))
        for tag in tags:
            # Tags API has no draft or prerelease flags; the version pattern
            # rejects anything that is not a stable major.minor.patch release.
            name = tag.get("name")
            if not isinstance(name, str):
                continue
            try:
                version = version_parts(name)
            except ValueError:
                continue
            if len(version) == 3 and version[:2] == series:
                newest = max(newest, version) if newest is not None else version
        if len(tags) < PAGE_SIZE:
            break
    else:
        raise RuntimeError("tags API pagination limit reached before the complete list was read")
    if newest is None:
        raise ValueError(f"no stable sing-box release found in series {requested}")
    return ".".join(map(str, newest))


def main():
    requested = os.environ.get("SING_BOX_VERSION", "1.14")
    defaults_file = Path(__file__).resolve().parents[1] / "config" / "defaults.env"
    defaults = dict(
        line.split("=", 1)
        for line in defaults_file.read_text().splitlines()
        if line and not line.startswith("#")
    )
    if os.environ.get("SING_BOX_RELEASES_API_URL"):
        raise ValueError(
            "SING_BOX_RELEASES_API_URL is deprecated; "
            "set SING_BOX_TAGS_API_URL to the repository tags URL"
        )
    api_url = os.environ.get("SING_BOX_TAGS_API_URL") or defaults["DEFAULT_SING_BOX_TAGS_API_URL"]
    resolved = resolve_version(requested, api_url)
    print(f"Resolved sing-box {requested} to {resolved}", file=sys.stderr)
    print(resolved)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"Unable to resolve sing-box version: {error}", file=sys.stderr)
        sys.exit(1)
