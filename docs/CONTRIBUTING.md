# Contributing

Bug reports, feature requests, and pull requests are welcome. For a larger change, open an issue first so the approach
can be discussed before implementation.

## Development prerequisites

- **OS:** Linux is the primary development and CI environment. macOS works if
  the native audio dependencies below are available. On Windows, use WSL2.
- **Python:** Python 3.12, the version used by CI and the container image.
- **uv:** Recommended for creating the virtual environment and installing
  Python dependencies. `pip` can be used instead.
- **Node.js and npm:** Node.js 22 and its bundled npm, as used by CI for the
  frontend.
- **SQLite:** Used through Python's standard-library `sqlite3` module; no
  separate server is needed. SQLite 3.38 or newer is required (the code uses
  `unixepoch()`); see [SQLite version](#sqlite-version). The `sqlite3`
  command-line tool is optional, for inspecting a development database.
- **Native tools:** `ffmpeg` and `ffprobe` for audio-related tests and
  development. The `pyacoustid` dependency also requires Chromaprint on the system
  (commonly a `chromaprint` or `libchromaprint` package).
- **Git:** To check out the repository and prepare changes.

Some audio or transcription workflows require model downloads or an LLM provider.
The test suite runs locally and requires no live provider credentials.

## Set up the Python environment

From the repository root:

```bash
uv venv --python 3.12
source .venv/bin/activate
uv pip install -r requirements.txt
uv pip install ruff==0.15.20
```

Without `uv`, create and activate a Python 3.12 virtual environment, then run
the equivalent `python -m pip install` commands inside it.

### SQLite version

Python uses the SQLite library it was built against. Ubuntu 22.04 includes SQLite
3.37.2, and `uv venv` reuses the system Python when the version matches, so
tests fail with `sqlite3.OperationalError: no such function: unixepoch`. Verify
with:

```bash
python -c "import sqlite3; print(sqlite3.sqlite_version)"
```

If it prints a version older than 3.38, recreate the environment with a
uv-managed Python, which bundles a recent SQLite:

```bash
rm -rf .venv
uv venv --python 3.12 --managed-python
```

## Set up and build the frontend

From the repository root:

```bash
cd frontend
npm ci
npm run build
```

The production build is written to `static/ui/`, where Flask serves the web
interface. While developing the frontend, these commands are also available:

```bash
npm run dev
npm run lint
npm run test
npm run test:browser
```

The Vite development server proxies API requests to the backend at
`localhost:8000`. See the [frontend development guide](../frontend/README.md)
for frontend structure and workflow details.

## Build and run the backend

The Python backend has no compilation step. Its source is under `src/`; install
the Python requirements above and set `PYTHONPATH=src` when running backend
commands from the repository root.

To build the application container from the repository root:

```bash
docker build -t minuspod:dev .
```

The Docker build includes the frontend build. For container configuration, see
the [installation guide](installation.md).

## Run tests and checks

Run the complete Python test suite *after building the frontend* (some tests
exercise the built UI and favicon routes and will fail if `static/ui/` is
missing):

```bash
python -m pytest tests/ -v
```

> `tests/conftest.py` adds `src/` to `sys.path`, so `PYTHONPATH=src`
is not needed for `pytest`.

Run a specific test file or directory by replacing `tests/` with its path, for
example:

```bash
python -m pytest tests/integration/test_root_redirect.py -v
```

Run the backend linter:

```bash
ruff check src tests
```

Run frontend checks from `frontend/`:

```bash
npm run lint
npm run test
npm run test:browser
npm run build
```

The browser tests require Playwright browsers. If they are missing, run
`npx playwright install chromium webkit` from `frontend/`.

CI also checks documentation links, dependency security, frontend design-guide
parity, and the backend's container import paths. Consult
[`ci.yml`](../.github/workflows/ci.yml) for the current CI commands.

The same Python tests run on macOS in
[`macos-tests.yml`](../.github/workflows/macos-tests.yml): nightly and on pull
requests that change `packaging/macos`.

## Pull requests

- Keep changes focused and include tests for behavior changes or bug fixes.
- Update relevant documentation when behavior, configuration, or workflows
  change.
- Run the relevant tests and checks above before opening a pull request.
- For changes that affect users, add an entry to `CHANGELOG.md` using the
  existing conventions.
- Follow the pull request template: problem, approach, and validation.

For release procedures and changelog conventions, see
[Releasing](releasing.md).
