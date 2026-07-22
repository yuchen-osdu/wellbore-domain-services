# Developer shortcuts extracted from README.md
# Usage: make <target>

.DEFAULT_GOAL := help

INDEX_URL ?= https://community.opengroup.org/api/v4/projects/465/packages/pypi/simple/
PORT ?= 8080
IMAGE_TAG ?= os-wellbore-ddms:dev
PKG ?=

.PHONY: help sync sync-prod lock lock-upgrade regenerate-requirements gen-requirements \
	test test-unit test-parallel test-serial lint run run-uvicorn \
	docker-build docker-run

help:
	@echo "Available targets:"
	@echo "  sync                     uv sync (prod + dev deps from uv.lock)"
	@echo "  sync-prod                uv sync --no-dev"
	@echo "  lock                     uv lock + regenerate requirements*.txt"
	@echo "  lock-upgrade             uv lock --upgrade + regenerate requirements*.txt"
	@echo "  lock-upgrade-package PKG=name  upgrade one package + regenerate requirements*.txt"
	@echo "  regenerate-requirements  ./scripts/regenerate-requirements.sh"
	@echo "  test / test-unit         unit tests with coverage (README)"
	@echo "  test-parallel            unit tests with pytest-xdist (-n auto)"
	@echo "  test-serial              unit tests marked serial only"
	@echo "  lint                     pylint app"
	@echo "  run PORT=$(PORT)         python main.py --port PORT --dev_mode 1"
	@echo "  run-uvicorn PORT=$(PORT) uvicorn app.wdms_app:wdms_app --port PORT"
	@echo "  docker-build IMAGE_TAG=… build ./build/Dockerfile"
	@echo "  docker-run PORT=… IMAGE_TAG=…  run local container (README)"

# --- Dependencies (README: Install / How to update Python dependencies) ---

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

# --- Tests (README: Unit Tests) ---

test: test-unit

test-unit:
	uv run python -m pytest \
		--junit-xml=unit_tests_report.xml \
		--cov=app --cov-report=html --cov-report=xml \
		tests/unit

test-parallel:
	uv run python -m pytest -n auto -m "not serial" tests/unit

test-serial:
	uv run python -m pytest -n 0 -m "serial" tests/unit

# --- Lint (CI pylint job) ---

lint:
	uv run pylint app

# --- Run locally (README: Run the service locally) ---

run:
	uv run python main.py --port $(PORT) --dev_mode 1

run-uvicorn:
	uv run uvicorn app.wdms_app:wdms_app --port $(PORT)

# --- Docker (README: Build WellboreDMS) ---

docker-build:
	docker build -t=$(IMAGE_TAG) --rm . -f ./build/Dockerfile

docker-run:
	docker run -d -p $(PORT):8080 \
		-e CLOUD_PROVIDER=local \
		-e USE_LOCALFS_BLOB_STORAGE_WITH_PATH="/tmp" \
		-e USE_INTERNAL_STORAGE_SERVICE_WITH_PATH="/tmp" \
		-e OS_WELLBORE_DDMS_DEV_MODE=True \
		-e USE_PARTITION_SERVICE=disabled \
		$(IMAGE_TAG)
