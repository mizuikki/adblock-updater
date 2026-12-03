# adblock-updater

A Docker service that keeps a sing-box binary rule set up to date. It downloads from sources you configure, validates each download with sing-box, and replaces the local `adblocksingbox.srs` file only after validation succeeds. No rule-source URL is enabled by default.

The image includes curl, Python, and a sing-box release selected at build time. Updates run immediately at startup and on a daily schedule, with automatic retries after failures. Existing rules remain available during network outages or invalid downloads.

## Quick start

Requirements: Docker Engine and Docker Compose v2 or later. Building the image requires access to Alpine package repositories and the configured sing-box release source.

```sh
cp .env.example .env
mkdir -p data state
```

Edit `.env` and set at least one of `DOWNLOAD_URL_1` through `DOWNLOAD_URL_4` to a trusted binary rule-set URL before starting. All four values are empty in the template. Create the host directories referenced by `DATA_PATH` and `STATE_PATH` first; the container refuses to create them itself. Then run:

```sh
docker compose build
docker compose up -d
docker compose logs -f --tail 100
```

Rules are stored in `./data/adblocksingbox.srs` by default. The previous file is saved as `adblocksingbox.srs.bak`. Mount this directory into your sing-box deployment, or set `DATA_PATH` in `.env` to an existing rules directory.

Execution history is appended to `./state/history.jsonl`; set `STATE_PATH` in `.env` to keep it elsewhere. This directory holds only updater state, so the rules directory can be shared with other software.

The default schedule is **04:30 UTC**. Set `TZ` to an IANA timezone and `UPDATE_TIME` to an `HH:MM` value to change it. The image does not contain an initial rule set; the first successful download creates it.

## Download sources

Official build URLs and empty rule-source defaults are defined in [`config/defaults.env`](config/defaults.env). Dockerfile build steps and the Python runtime read this file. Compose forwards user configuration without duplicating URL defaults.

| Setting | Default | Purpose |
| --- | --- | --- |
| `APK_MIRROR` | `https://dl-cdn.alpinelinux.org/alpine` | Alpine repository base URL; the image's release branch and `main`/`community` paths are appended automatically |
| `SING_BOX_RELEASE_BASE_URL` | `https://github.com/SagerNet/sing-box/releases/download` | Base URL for the selected sing-box release archive |
| `SING_BOX_TAGS_API_URL` | `https://api.github.com/repos/SagerNet/sing-box/tags` | Repository tags API used to resolve the newest stable patch in a version series |
| `SING_BOX_DOWNLOAD_URL` | Empty | Full archive URL; takes precedence over the release base URL |
| `DOWNLOAD_URL_1` | Empty | Primary rule source; configure this or at least one fallback source |
| `DOWNLOAD_URL_2` through `DOWNLOAD_URL_4` | Empty | Optional fallback rule sources, tried in order |

`SING_BOX_RELEASES_API_URL` has been replaced by `SING_BOX_TAGS_API_URL`. A non-empty legacy value fails the build with a clear message instead of reading the wrong endpoint.

For example, configure your own mirrors and rule sources in `.env`. These `example.com` URLs are illustrative and must be replaced with real URLs:

```dotenv
APK_MIRROR=https://packages.example.com/alpine
SING_BOX_RELEASE_BASE_URL=https://releases.example.com/sing-box
DOWNLOAD_URL_1=https://rules.example.com/adblocksingbox.srs
DOWNLOAD_URL_2=https://backup.example.com/adblocksingbox.srs
```

The release archive URL is constructed as:

```text
<release-base>/v<version>/sing-box-<version>-linux-<architecture>-musl.tar.gz
```

For a mirror with a different layout, set `SING_BOX_DOWNLOAD_URL` to a complete archive URL. The archive must contain the compatible sing-box executable inside one top-level directory, matching the upstream archive layout. The full URL is used as supplied; choose an archive for the target architecture.

Unset or empty rule sources are disabled; configure at least one source. With no configured source, startup reports a configuration error and exits with status `2` before making any download requests. With the default restart policy, Docker retries startup until the configuration is corrected. Empty build-source values use the official defaults. Third-party mirrors and proxies are opt-in.

Choose rule sources whose filtering policy and format suit your sing-box configuration. Validation checks that the downloaded SRS file can be parsed; it does not evaluate the filtering policy. Each fallback URL should provide an alternative copy of the intended rule set.

Build-source changes require rebuilding the image. Runtime configuration changes require recreating the container:

```sh
# After changing a build source or version, or refreshing patch releases:
docker compose build --pull --no-cache
docker compose up -d --force-recreate

# After changing only runtime settings:
docker compose up -d --force-recreate
```

## Configuration

Copy `.env.example` to `.env` and edit the values you need. Local `.env` files and downloaded rules are excluded from Git and the Docker build context.

| Setting | Default | Description |
| --- | --- | --- |
| `ALPINE_VERSION` | `3.24` | Track Alpine 3.24.x patches; an exact version is also supported |
| `SING_BOX_VERSION` | `1.14` | Track stable sing-box 1.14.x patches; an exact version is also supported |
| `DATA_PATH` | `./data` | Host directory mounted at `/data` |
| `TZ` | `UTC` | Schedule and log timezone |
| `UPDATE_TIME` | `04:30` | Daily update time in the configured timezone |
| `UPDATE_BUDGET_SECONDS` | `180` | Total budget for one update, including requests, retries, and validation |
| `CONNECT_TIMEOUT_SECONDS` | `10` | curl connection timeout |
| `REQUEST_TIMEOUT_SECONDS` | `45` | Maximum request-phase budget for each source |
| `CURL_RETRIES` | `2` | Maximum additional curl attempts within a source's time budget |
| `VALIDATION_TIMEOUT_SECONDS` | `15` | Maximum time for each sing-box validation |
| `RETRY_DELAYS_SECONDS` | `30,60,120,300,1800` | Scheduler retry delays; the final delay repeats until success |
| `UPDATER_NETWORK` | `adblock-updater` | Docker network name |
| `UPDATER_NETWORK_EXTERNAL` | `false` | Use an existing network instead of creating a project network |

To join an existing Docker network:

```dotenv
UPDATER_NETWORK=shared-services
UPDATER_NETWORK_EXTERNAL=true
```

### Version selection

The defaults follow patch releases within the selected series:

```dotenv
ALPINE_VERSION=3.24
SING_BOX_VERSION=1.14
```

The official `alpine:3.24` tag follows the newest Alpine 3.24.x patch. During the image build, `SING_BOX_VERSION=1.14` queries the tags API, reads its pages, and chooses the highest stable 1.14.x version by numeric version order. Prerelease tags such as `v1.15.0-alpha.16` do not match the stable version pattern and are ignored; draft releases have no tag and are never selected. It never accepts another series such as 1.15.x. API failures, incomplete pagination, or no matching release fail the build explicitly. Tags pages are around 5 KB each, so the lookup stays small even when several pages are read.

Use exact versions such as `ALPINE_VERSION=3.24.4` and `SING_BOX_VERSION=1.14.7` to retain a specific patch. Exact sing-box versions do not query the API. Setting `SING_BOX_DOWNLOAD_URL` also skips version resolution and uses that URL directly.

To refresh patches, run `docker compose build --pull --no-cache` and then `docker compose up -d --force-recreate`. `--pull` refreshes the base image tag; `--no-cache` reruns the version lookup and downloads. Existing containers retain their installed versions until replaced. All version lookup happens during the build; rule updates only download rules. Newer rule-set formats may require changing the selected sing-box series.

## Operations

Run one update inside the running container:

```sh
docker compose exec adblock-updater python3 /app/update_rules.py
```

Run once without starting the daily scheduler:

```sh
docker compose run --rm adblock-updater --once
```

Both commands return the update's exit status: `0` on success, `1` on update failure, `2` on configuration or startup failure, and `75` if another update holds the lock. A failure remains nonzero even when existing rules are retained. Concurrent updates use the same lock, which is released automatically when a process exits.

Inspect the recorded history without reading logs:

```sh
docker compose run --rm adblock-updater --status
docker compose run --rm adblock-updater --status --json
```

The status output shows the current rules file, the last attempt and last success, the next scheduled run, and how many events are recorded. It exits with `0` when the last attempt succeeded, `1` when it failed, and `2` when no attempt is recorded. Each update appends events to `history.jsonl`: startup, update start, source failures, successful updates, failures, retries, clock changes, and shutdown. Source URLs are recorded without credentials or query strings. The file is trimmed to its most recent 2048 lines after it exceeds 1 MiB, so it does not grow without bound.

Logs include failed sources, successful updates, retry delays, and the next scheduled run. Compose rotates this service's logs at 10 MiB and retains three files. A running container indicates that the scheduler is active; check the logs for update results.

The container runs with a read-only root filesystem, no Linux capabilities, and `no-new-privileges`. It writes only to `/data`, `/state`, and a `tmpfs` mounted at `/tmp` for validation scratch space.

Each update downloads to a temporary file in the rules directory, validates it, backs up the previous rules, and atomically replaces the final file. Empty or invalid downloads are rejected, and fallback sources are tried when configured. Connection, request, validation, and overall job budgets prevent stalled requests from blocking the scheduler indefinitely.

After a failure, the scheduler retries after 30 seconds, 1 minute, 2 minutes, 5 minutes, and then every 30 minutes. Success restores the daily schedule. Retry delays use a monotonic clock; host clock corrections recalculate the daily schedule. Shutdown cancels active update processes and removes their temporary files.

## Development

Python code uses only the standard library and requires Python 3.11 or later on Linux. The image supports Linux amd64, arm64, armv7, and 386; use a corresponding Docker build platform when building for a different architecture.

Install the development tools in a virtual environment:

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-dev.txt
```

Ruff lint and formatting settings and Pyright's `basic` type checks are configured in `pyproject.toml`. Both tools check the runtime scripts, build-time resolver, and tests. Pyright targets Python 3.11 on Linux and uses the `scripts` directory as an additional import path. Development tool versions are pinned in `requirements-dev.txt` and are not installed in the runtime image.

Run the same checks used by GitHub Actions:

```sh
python -m ruff check .
python -m ruff format --check .
python -m pyright
python -m unittest discover -s tests -v
```

To apply safe lint fixes and formatting:

```sh
python -m ruff check --fix .
python -m ruff format .
```

The `Checks` workflow runs on pushes and pull requests with Python 3.11 and 3.14. For image and container validation, run:

```sh
docker compose --env-file /dev/null config -q
docker compose --env-file /dev/null build
python3 tests/container_smoke.py
python3 tests/build_sources.py
```

Unit tests cover source defaults and overrides, numeric version selection, release pagination, failure preservation, fallback validation, backups, locking, time budgets, and scheduling. Container tests exercise real curl and sing-box with a local HTTP fixture, including DNS failure recovery and shutdown. Build-source tests check custom release APIs, version series, release prefixes, and complete archive URLs. These tests use temporary data and do not modify your configured rules directory.

## License

Licensed under the [MIT License](LICENSE).

## References

- [Docker build variables](https://docs.docker.com/build/building/variables/)
- [Ruff configuration](https://docs.astral.sh/ruff/configuration/)
- [Pyright configuration](https://github.com/microsoft/pyright/blob/main/docs/configuration.md)
- [Alpine repositories](https://wiki.alpinelinux.org/wiki/Repositories)
- [GitHub tags API](https://docs.github.com/en/rest/repos/repos#list-repository-tags)
- [sing-box rule-set source format](https://sing-box.sagernet.org/configuration/rule-set/source-format/)
