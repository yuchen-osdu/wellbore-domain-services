# Wellbore DMS - Test suites

This page maps every Python test suite in the repository to the place where it runs. Use it to decide which suite
to run, which CI job exercises it, and which suite can act as an acceptance test.

## Overview

| Suite | Location | Framework | Runs against | CI job |
|---|---|---|---|---|
| Unit | [tests/unit](./unit) | pytest (+ pytest-randomly, pytest-xdist) | In-process app, mocked services | `compile-and-unit-test` (build stage) |
| Functional (integration / acceptance) | [tests/integration/functional](./integration/functional) | pytest, requests-based client (`wdms_client`) | A deployed Wellbore DMS | see below |
| Performance | [tests/performance](./performance) | k6 (JavaScript scripts) | A deployed Wellbore DMS | not run in CI |

The functional suite is one pytest tree. Which tests run, and where, is decided by the runner script and its
`--filter-tag` argument, not by separate test code. See [integration/README.md](./integration/README.md) for the
functional test options (`--environment`, `--param`, `--filter-tag`, `--retry-on-error`, ...).

## Where the functional suite runs

| Runner | CI jobs | Stage |
|---|---|---|
| [baremetal/run-acceptance-tests.sh](./baremetal/run-acceptance-tests.sh) | `cimpl-dev-acceptance-test-python`, `cimpl-dev-backup-acceptance-test-python`, `cimpl-prod-acceptance-test-python` | acceptance |
| [baremetal/run-integration-tests.sh](./baremetal/run-integration-tests.sh) | CIMPL baremetal integration (disabled in this repo, `DISABLE_INTEGRATION_TEST: true`) | integration |
| [gc/run-integration-tests.sh](./gc/run-integration-tests.sh) | `gc-acceptance-test-python` | acceptance |
| `devops/azure/azure-wellbore.yml` | `azure_test_py` | integration |

Both baremetal runners pass `--filter-tag='!search'` and `--retry-on-error=503`. The Azure and GC runners also use
`--filter-tag=!search`. Today no functional test carries the `search` tag, so the filter excludes nothing. It is kept
so that search-dependent tests, which rely on an external Search service, stay out of acceptance if they are added.

The acceptance runner also writes `test-results.log` (artifact of the acceptance jobs) and Allure results.

### Transient 5xx errors

`--retry-on-error=503` retries a request up to 4 times with a 10 second delay, only when the status is 5xx. It
dampens short outages of the shared CIMPL environment and does not hide 4xx product defects.

## Acceptance policy

A functional test is a good acceptance candidate when it:

- checks externally observable API behavior only;
- needs no knowledge of application internals;
- runs against a deployed environment with the generated environment file only;
- is stable, meaning it creates its own data (the CRUD create builders in `wdms_client` generate a fresh UUID per
  run) and does not rely on records left by earlier runs.

Rules for changing what runs as acceptance:

1. The acceptance stage already runs the functional tree through `run-acceptance-tests.sh`. Do not create a second
   suite and do not move files between directories to "promote" tests.
2. Narrow or widen the set with `--filter-tag`, not by copying tests. Add a tag to the exclusion list when it is
   known to be unstable or depends on an external service.
3. Prefer a separate CI job for a newly enabled group (for example a slow or service-dependent tag) instead of
   enlarging the existing job, and measure its flakiness first.
4. Unit tests are not acceptance tests. They stay a build gate.
5. Dev2 and GC acceptance jobs are environment specific and are outside this policy. Provider-specific logic
   belongs in the runner scripts and CI variables, not in test assertions.

## Unit tests

Configuration is in [unit/pytest.ini](./unit/pytest.ini). CI runs the suite through the shared `python.yml` template
with these options (see `PYTEST_OPTIONS` in [.gitlab-ci.yml](../.gitlab-ci.yml)):

```
--durations=25 --strict-markers -rs
```

`-rs` prints the reason of every skipped test in the job log. Skips are intentional and every skip carries an
explicit reason, for example the legacy `global app.conf.Config corruption` skips, tests that need Dask, and
the stats-worker tests skipped since the bulk io backend refactor.

Run the suite locally (see also the main [README.md](../README.md)):

```bash
python -m pytest --junit-xml=unit_tests_report.xml --cov=app --cov-report=html --cov-report=xml tests/unit
python -m pytest -n auto -m "not serial" tests/unit    # pytest-xdist, skips tests marked "serial"
python -m pytest -n 0 -m "serial" tests/unit           # only tests marked "serial"
pylint app                                             # lint, as in the CI pylint job
```

Markers (`slow`, `serial`, `perf`, `hypothesis`, `statistics`, `chunking`) are registered in `pytest.ini`;
`--strict-markers` fails the run on a misspelled marker.

## Run the functional suite locally

```bash
python tests/integration/gen_postman_env.py --token ${token} --base_url ${appUrl} \
  --cloud_provider baremetal --acl_domain ${acl_domain} --legal_tag ${legal_tag} \
  --data_partition ${data_partition}

cd tests/integration
pytest ./functional --environment="./generated/postman_environment.json" \
  --filter-tag='!search' -p no:randomly --retry-on-error=503
```
