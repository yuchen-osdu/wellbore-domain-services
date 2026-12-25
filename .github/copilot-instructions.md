# Copilot Instructions — Wellbore Domain Services (WDMS)

## Project Overview

Wellbore Data Management Services (WDMS) is an OSDU (Open Subsurface Data Universe) microservice providing REST APIs for wellbore-related data (wells, wellbores, well logs, trajectories, dipsets). It can run standalone or paired with [WDMS-worker](https://community.opengroup.org/osdu/platform/domain-data-mgmt-services/wellbore/wellbore-domain-services-worker) for bulk data operations.

## Build & Install

Requires Python >=3.12. Dependencies resolve from a private OSDU PyPI index
(`https://community.opengroup.org/api/v4/projects/465/packages/pypi/simple/`),
configured in `pyproject.toml`'s `[[tool.uv.index]]`.

Dependency management uses **uv**. `uv.lock` (resolved from `pyproject.toml`) is
the source of truth.

```bash
# create/refresh the .venv from the lock (incl. dev tooling)
uv sync --extra dev
```

`requirements.txt` / `requirements_dev.txt` are **generated exports** of the lock,
kept only because the Dockerfiles and the OSDU GitLab CI templates install with
`pip -r`. Do not hand-edit them. After changing dependencies in `pyproject.toml`:

```bash
./scripts/regenerate-requirements.sh   # runs uv lock + uv export for both files
```

`uv` uses `index-strategy = "unsafe-best-match"` (in `[tool.uv]`) so it merges the
private index with PyPI and picks the newest compatible version — matching the
behaviour of the previous `pip --extra-index-url` setup. The CI job
`verify_existing_requirements` enforces that `uv.lock` is current
(`uv lock --locked`) and that the exported `requirements*.txt` match the lock.

`requirements_dev.txt` is a superset of `requirements.txt` — use it for development.

To install with plain pip instead of uv (e.g. matching the Docker build):

```bash
pip install -r requirements_dev.txt \
  --extra-index-url "https://community.opengroup.org/api/v4/projects/465/packages/pypi/simple/"
```

Dependencies are managed with **uv** (see `pyproject.toml`'s `[[tool.uv.index]]` and `uv.lock`). Do not hand-edit `requirements*.txt`; regenerate them with `./scripts/regenerate-requirements.sh`. Use `uv sync --extra dev` to (re)create the `.venv`.

## Run

```bash
python main.py --port 8080 --dev_mode 1
# or
uvicorn app.wdms_app:wdms_app --port 8080
```

### Local standalone development (no real cloud)

`start_app.sh` runs WDMS against on-disk storage/blob instead of a cloud provider by setting:

```bash
export CLOUD_PROVIDER=local
export USE_INTERNAL_STORAGE_SERVICE_WITH_PATH=./tmpstorage   # fake OSDU Storage on disk
export USE_LOCALFS_BLOB_STORAGE_WITH_PATH=./tmpblob          # local blob storage on disk
```

It also points WDMS at a local worker via `-e SERVICE_HOST_WDMS_WORKER http://localhost:8081`. `start_worker.sh` runs that worker (`uvicorn wdmsworker.app:app --port 8081`), available from the `osdu-wbddms-worker` dev dependency. The `-e KEY VALUE` flag on `main.py` sets/overrides any env var in the service process.

## Test

```bash
# Full unit test suite with coverage
python -m pytest --junit-xml=unit_tests_report.xml --cov=app --cov-report=html tests/unit

# Run a single test file
python -m pytest tests/unit/path/to/the_test.py

# Run a single test
python -m pytest tests/unit/path/to/the_test.py::TestClass::test_name

# Run in parallel (skip serial tests)
python -m pytest -n auto -m "not serial" tests/unit

# Skip slow and serial tests
python -m pytest -m "not serial and not slow" tests/unit
```

Tests are randomly ordered by default (pytest-randomly) to detect inter-test dependencies. The seed is printed at the start of each run.

## Lint

```bash
pylint app/
```

Configured in `pyproject.toml` — `missing-docstring`, `line-too-long`, `too-few-public-methods`, and `fixme` are disabled.

Structure is checked separately by import contracts in `.importlinter` (CI job `import-contracts`):

```bash
lint-imports   # import-linter is a dev dependency (uv sync --extra dev)
```

See `AGENTS.md` for the layering rules, the optional git hooks (`scripts/git-hooks/`) and the refactoring backlog.

## Architecture

### Layers

```
main.py               → Click CLI entrypoint
app/wdms_app.py       → FastAPI app factory (middleware, routers, exception handlers)
app/routers/          → API route handlers grouped by resource/feature
app/injector/         → Cloud-provider-specific dependency injection
app/bulk_persistence/ → Abstract BulkIO interface + implementations
app/clients/          → OSDU service clients (Storage, Search, Schema)
app/model/            → Entity models and schemas
app/auth/             → OSDU token authentication/authorization
app/conf.py           → Environment-variable-based configuration
```

### Router groups (`app/routers/`)

| Subdir/file | Purpose |
|---|---|
| `ddms_v3/` | Main v3 entity APIs (Well, Wellbore, WellLog, Trajectory, Dipset) |
| `bulk/` | Bulk data read/write with consistency checks |
| `log_recognition/` | Curve unit inference |
| `search/` | OSDU Search integration |
| `delete/` | Cascading deletes |
| `sessions.py` | Bulk session management |
| `about.py` / `probes.py` | Version info and health probes |

### Cloud Provider Injection (`app/injector/`)

Each cloud has its own injector (`aws_injector.py`, `az_injector.py`, `gc_injector.py`, `ibm_injector.py`, `baremetal_injector.py`) that configures blob storage, logging, and tracing. The active provider is selected via environment variables at startup.

### Bulk Data Layer

- **Abstract interface**: `app/bulk_persistence/bulk_io.py` (`BulkIO` class)
- **WDMS-worker** — the only implementation (`BulkIOWdmsWorker`, wired in `app/injector/main_injector.py`). All bulk operations are delegated to the external worker service at `SERVICE_HOST_WDMS_WORKER`, which must be set for bulk endpoints to work. The old in-process Dask implementation has been removed; remaining "Dask" mentions in comments and config descriptions are stale.

To verify WDMS-worker is active:
```bash
curl "$OSDU_BASE_URL/api/os-wellbore-ddms/version" -H "Authorization: Bearer $TOKEN"
# look for "enable_wdms_bulk_worker": "True"
```

## Key Conventions

### Test organization

- Test files mirror the app structure: `tests/unit/<module>/<module>_test.py`
- Test file naming uses the `*_test.py` suffix (not `test_*.py`)
- Async tests use `pytest-asyncio`
- Shared fixtures live in `conftest.py` files

### Test markers

| Marker | Meaning |
|---|---|
| `@pytest.mark.serial` | Must not run in parallel — use `-m serial` to run only these |
| `@pytest.mark.slow` | Long-running — skip with `-m "not slow"` |
| `@pytest.mark.perf` | Performance tests |
| `@pytest.mark.hypothesis` | Property-based tests |
| `@pytest.mark.statistics` | Statistics API tests |
| `@pytest.mark.chunking` | Bulk chunking tests |

Markers and default options (`--strict-markers`, `--durations=25`, randomly ordering) are declared in `tests/unit/pytest.ini`.

### Configuration

All runtime config is via environment variables, defined as typed dataclasses in `app/conf.py`. New config should be added there.

### OSDU entity pattern

Entity APIs follow the pattern: CRUD over OSDU Storage records + bulk data I/O via `BulkIO`. Record structures conform to OSDU schemas validated via `wellbore-schema-manipulation`.

### CI

The project uses **GitLab CI** (`.gitlab-ci.yml`) with multi-cloud deployments (Azure, AWS, GCP, IBM). The `verify_existing_requirements` job enforces that `uv.lock` is current and the exported `requirements*.txt` match it.
