# Developer and CI shortcuts. Prefer these targets over raw commands.
# Usage: make <target>
# CI tip: set PY=python when a venv is already active (skips `uv run`).

.DEFAULT_GOAL := help

INDEX_URL ?= https://community.opengroup.org/api/v4/projects/465/packages/pypi/simple/
PORT ?= 8080
IMAGE_TAG ?= os-wellbore-ddms:dev
DOCKERFILE ?= ./build/Dockerfile
EXTRA_TAGS ?=
DOCKER_BUILD_ARGS ?=
PKG ?=
PYTEST_ARGS ?=
# Local default uses uv; override in CI, e.g. make test-unit PY=python
PY ?= uv run python

.PHONY: help sync sync-prod lock lock-upgrade lock-upgrade-package \
	regenerate-requirements gen-requirements verify-requirements \
	test test-unit test-parallel test-serial lint type-check type-check-update-baseline run run-uvicorn \
	docker-build docker-run

help:
	@echo "Available targets:"
	@echo "  sync                     uv sync (prod + dev deps from uv.lock)"
	@echo "  sync-prod                uv sync --no-dev"
	@echo "  lock                     uv lock + regenerate requirements*.txt"
	@echo "  lock-upgrade             uv lock --upgrade + regenerate requirements*.txt"
	@echo "  lock-upgrade-package PKG=name  upgrade one package + regenerate requirements*.txt"
	@echo "  regenerate-requirements  ./scripts/regenerate-requirements.sh"
	@echo "  verify-requirements      uv lock --locked + regenerate (CI drift check)"
	@echo "  test / test-unit         unit tests with coverage (PYTEST_ARGS= for extras)"
	@echo "  test-parallel            unit tests with pytest-xdist (-n auto)"
	@echo "  test-serial              unit tests marked serial only"
	@echo "  lint                     pylint app (override PY=python in CI)"
	@echo "  type-check               ty check app, failing only on diagnostics not in scripts/ty-baseline.json"
	@echo "  type-check-update-baseline  rewrite scripts/ty-baseline.json from the current diagnostics"
	@echo "  run PORT=$(PORT)         python main.py --port PORT --dev_mode 1"
	@echo "  run-uvicorn PORT=$(PORT) uvicorn app.wdms_app:wdms_app --port PORT"
	@echo "  docker-build             build image (IMAGE_TAG, DOCKERFILE, EXTRA_TAGS, DOCKER_BUILD_ARGS)"
	@echo "  docker-run PORT=… IMAGE_TAG=…  run local container (README)"

# --- Dependencies ---

sync:
	uv sync

sync-prod:
	uv sync --no-dev

lock: regenerate-requirements

lock-upgrade:
	uv lock --upgrade
	./scripts/regenerate-requirements.sh

lock-upgrade-package:
	@test -n "$(PKG)" || (echo "Usage: make lock-upgrade-package PKG=<name>"; exit 1)
	uv lock --upgrade-package $(PKG)
	./scripts/regenerate-requirements.sh

regenerate-requirements:
	./scripts/regenerate-requirements.sh

# Alias kept for the target name that already exists on master.
gen-requirements: regenerate-requirements

verify-requirements:
	uv lock --locked
	./scripts/regenerate-requirements.sh

# --- Tests ---

test: test-unit

test-unit:
ifeq ($(WITH_COVERAGE),0)
	$(PY) -m pytest \
		--junit-xml=unit_tests_report.xml \
		$(PYTEST_ARGS) \
		tests/unit
else
	$(PY) -m pytest \
		--junit-xml=unit_tests_report.xml \
		--cov=app --cov-report=html --cov-report=xml \
		$(PYTEST_ARGS) \
		tests/unit
endif

test-parallel:
	$(PY) -m pytest -n auto -m "not serial" $(PYTEST_ARGS) tests/unit

test-serial:
	$(PY) -m pytest -n 0 -m "serial" $(PYTEST_ARGS) tests/unit

# --- Lint ---

lint:
	$(PY) -m pylint app

# scripts/ty-baseline.json lists the known diagnostics (keyed by file, rule and column, not line),
# so only new ones fail. Update it after fixing diagnostics, never to hide new ones.
type-check:
	$(PY) -m ty check app --baseline scripts/ty-baseline.json

type-check-update-baseline:
	$(PY) -m ty check app --baseline scripts/ty-baseline.json --update-baseline

# --- Run locally ---

run:
	$(PY) main.py --port $(PORT) --dev_mode 1

run-uvicorn:
	$(PY) -m uvicorn app.wdms_app:wdms_app --port $(PORT)

# --- Docker ---

docker-build:
	docker build -t=$(IMAGE_TAG) $(EXTRA_TAGS) --rm . -f $(DOCKERFILE) $(DOCKER_BUILD_ARGS)

docker-run:
	docker run -d -p $(PORT):8080 \
		-e CLOUD_PROVIDER=local \
		-e USE_LOCALFS_BLOB_STORAGE_WITH_PATH="/tmp" \
		-e USE_INTERNAL_STORAGE_SERVICE_WITH_PATH="/tmp" \
		-e OS_WELLBORE_DDMS_DEV_MODE=True \
		-e USE_PARTITION_SERVICE=disabled \
		$(IMAGE_TAG)
