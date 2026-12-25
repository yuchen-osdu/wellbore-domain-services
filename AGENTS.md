# Wellbore DDMS — code-quality brief for agents

This file tells coding agents how to do **behaviour-preserving quality work** in this repo.
For build, run and test commands and the architecture overview, read
[`.github/copilot-instructions.md`](.github/copilot-instructions.md) first; it is not repeated here.

## What "quality" means here, in priority order

1. **Structure.** Clear layers, no package cycles, feature routers that don't reach into each other.
   Tangled structure confuses agents as much as people, so this is where the effort goes.
2. **Correctness.** Async misuse, skipped cleanup, catastrophic regexes: things that misbehave at runtime.
3. **Complexity.** Functions too large to reason about.
4. **Style** (syntax idioms, type-hint spelling, fixture parentheses). Fix it only in lines you're already changing for
   another reason. **Never open a style-only change.** Mixed style doesn't hurt an agent's understanding, and a style sweep costs review time for no structural gain.

A refactor that changes behaviour is a bug, even if it makes the code nicer.

---

## Guardrails: CI is the gate

These CI jobs decide whether a change is acceptable:

| CI job | Checks |
|---|---|
| `import-contracts` | the import contracts in [`.importlinter`](.importlinter) (`lint-imports`) |
| `pylint` | `pylint app` must not score below the floor set with `--fail-under` in `.gitlab-ci.yml` |
| `compile-and-unit-test` | the unit tests, including the OpenAPI spec test and `tests/unit/structure/import_contracts_test.py` |
| `verify_existing_requirements` | `uv.lock` and `requirements*.txt` match `pyproject.toml` |

The optional git hooks in `scripts/git-hooks/` run the same checks before a commit or push, so you get the answer
earlier. See *Optional git hooks* in [`README.md`](README.md). If they are enabled, don't bypass them; if you think
a check is wrong, stop and report it instead of working around it.

### Definition of done (every change)
1. The CI checks above pass (or the hooks, which run the same checks).
2. **API contract unchanged.** The spec test compares the generated OpenAPI spec with `docs/api/community/v1/openapi.json`,
   and when they differ it **rewrites that file**. For a refactor that is a regression: `git checkout docs/api/community/v1/openapi.json` and fix the code. Commit a spec change only when the task asks for one.
3. **Import contracts: ignore lists only shrink.** When you fix a structural item below, delete its `ignore_imports` lines from
   [`.importlinter`](.importlinter) in the same commit. Never add an entry to make a change pass.
4. One concern per change, small enough to review in one sitting. Moving code is fine in larger diffs if the move is pure
   (no edits mixed in); put any follow-up edits in a separate commit.

## Hard constraints

- **Do not edit test assertions or delete tests** to make a change pass. If a test seems wrong, stop and report it.
  Before restructuring thinly covered code, add characterisation tests in a separate commit that pin down current behaviour.
- **Do not change the public surface:** routes, path/query parameter names, status codes, response models, Pydantic field
  names/aliases/defaults/types, env-var names in `app/conf.py`.
- **When moving a symbol, keep the old import path working** (re-export from the old module) unless the task says otherwise.
  Tests, `wdms_client/` and the worker may import it. Remove re-exports in a later, separate change.
- **Do not touch dependencies:** `pyproject.toml` dependencies, `uv.lock`, `requirements*.txt`. No new runtime dependencies.
- **Do not change provider behaviour** in `app/injector/*` or `provider/` without a test proving it unchanged.
- **Bulk data path** (`app/bulk_persistence/`, `app/routers/bulk/`) is performance-sensitive: no extra copies, conversions or passes over DataFrames/Arrow tables.

---

## 1. Structure

### Intended layering

```
app.wdms_app, app.lifespan, app.middleware        app factory and HTTP plumbing
app.routers.<feature>                              HTTP layer: one package per feature, no cross-feature imports
app.routers.{common_parameters,record_utils,record_validation,dependency}   the only router code shared between features
app.bulk_persistence, app.clients, app.consistency, app.auth, app.tenant   domain and infrastructure
app.model, app.conf, app.helper, app.utils         leaves: depend on nothing above them
```

These rules are encoded in [`.importlinter`](.importlinter) and checked by the CI job `import-contracts`:

```bash
lint-imports   # import-linter is a dev dependency (uv sync --extra dev)
```

| Contract | Rule |
|---|---|
| `only-app-factory-uses-routers` | Nothing below the HTTP layer imports `app.routers` or `app.wdms_app`. |
| `feature-routers-independent` | `about`, `bulk`, `ddms_v3`, `delete`, `log_recognition`, `probes`, `schemas`, `sessions` don't import each other. |
| `shared-router-code-is-below-features` | `common_parameters`, `dependency`, `record_utils`, `record_validation` don't import any feature router. Moving code into a shared module is only a fix if it stops depending on features. |
| `model-is-a-leaf` | `app.model` doesn't import persistence, consistency, clients, injector or context. |
| `no-cycles-between-packages` | No import cycles between sibling packages, in `app` and in `app.routers`. |

All contracts are kept. The `ignore_imports` entries are the existing violations, and they are the backlog below.
Their number is pinned as `KNOWN_VIOLATIONS` in `tests/unit/structure/import_contracts_test.py`: the test fails if an
entry is added, and when entries are removed until the number is lowered to match, so it only goes down.

A new package under `app/` or `app/routers/` must be added to the contract that fits it, in the same change.
There are no module-level import cycles; the debt is package-level.

### Structural backlog

Each item removes the `.importlinter` ignore lines listed with it. Do them roughly in this order; the first two unlock most of the rest.

| # | Problem | Fix | Ignores removed |
|---|---|---|---|
| ~~S1~~ | **Done:** moved to `app/routers/dependency/bulk_dependencies.py`; the old path re-exports it. | — | 6 |
| ~~S2~~ | **Done:** `DMSV3RouterUtils` moved to `app/routers/record_validation.py`; `get_api_config` (used only by `ddms_v3`) stays in `ddms_v3_utils`, which re-exports the moved names. | — | 2 + 2 cycle cuts |
| S3 | `bulk` ↔ `sessions` cycle: `bulk_routes` imports `sessions`, `sessions` imports `bulk.utils.get_data_consistency_checks`. | Move the shared session/consistency helpers out of both feature packages. | 2 + 1 cycle cut |
| S4 | `routers/delete/delete_bulk_data.py` holds record-deletion logic called by 3 `ddms_v3` routers. | Move the logic below the HTTP layer (propose the location in the change, e.g. `app/bulk_persistence`), keep the route in `delete`. | 3 |
| S5 | `app/errors/exception_handlers.py` imports `BulkStatisticsHTTPException` and its handler from `routers/bulk/statistics_routes.py`. | Move the exception and handler into `app/errors`; re-export. | 1 |
| S6 | `app/model/log_bulk.py` imports `BulkURI` from `app.bulk_persistence`. | `BulkURI` is a value type: move it to `app.model`; re-export from `app.bulk_persistence`. | 2 |
| S7 | `app/model/api_configuration.py` wires consistency checks into the model. | Move the wiring into `app.consistency` or a config module; the model keeps only data. | 4 |
| S8 | `app.context` → `app.injector.app_injector`, and `app.injector.main_injector` → `app.bulk_persistence` close a package cycle. | Analyse first, then propose; injector changes affect every provider. | 2 |
| S9 | `app/routers/search/search_wrapper.py` has no `__init__.py` and is imported nowhere. | Confirm it's dead (including `wdms_client/` and the worker repo), then delete it. | — |
| S10 | Re-export shims left behind by moves: `app/routers/bulk/bulk_routes_dependencies.py` (S1) and the `DMSV3RouterUtils` / `entity_names` re-export in `app/routers/ddms_v3/ddms_v3_utils.py` (S2). Nothing in this repo, `wdms_client/` or the worker imports them. | Delete each shim and its test one release after the move merged; add new shims to this row. | — |

## 2. Correctness

Things that misbehave at runtime. One issue per change, each with a test that shows the behaviour is preserved.

- **Blocking I/O in async code**, such as synchronous `open()` inside an `async def` in `app/bulk_persistence/`. It blocks the event loop.
- **Cleanup after `yield` that can be skipped**, in context managers and generators: use `try/finally`.
- **Regular expressions with super-linear backtracking**. Add tests for the current matches and edge cases before rewriting.
- **`async def` functions that never await.** Turning one into `def` moves a route into the threadpool, which changes
  concurrency, and FastAPI dependencies and overrides may rely on a coroutine. Decide per call site; don't sweep.

## 3. Complexity

Functions too large to reason about, measured as cognitive complexity (any complexity tool will do). The worst are in
`app/wdms_app.py`, `app/conf.py`, `app/bulk_persistence/` (consistency checks, sessions storage, dataframe columns),
`app/clients/storage_service_blob_storage.py`, `app/routers/bulk/bulk_routes.py` and
`app/routers/record_validation.py`. Several overlap with S1–S4: do
the move first, then simplify. Where coverage is thin, add tests first.

Extract well-named helpers within the module; don't restructure across modules in the same change.

## 4. Style — only in lines you're already changing

Type-hint spelling (`Union` vs `X | Y`), redundant FastAPI `response_model` (careful: it also filters the output at
runtime), `Annotated` dependencies, fixture style, `pytest.raises` hygiene, duplicated string literals. These are
deliberately **not** work items.

## Workflow per task

1. **Scope:** one backlog item (S-number, rule, or function) per task. Note other findings in your summary instead of fixing them.
2. **Baseline:** run `lint-imports` and the tests for the area; add characterisation tests first if coverage is thin.
3. **Change:** pure moves and edits in separate commits.
4. **Verify:** run the CI checks locally (or let the hooks run them).
5. **Summarise:** what changed, which `ignore_imports` entries it removed, what you deliberately left, and any tests you added.

## Not in scope for agents
- TODO comments: list them, don't remove them. A human decides.
- Security findings and `provider/`: report only.
- Changing `.importlinter` contracts themselves (as opposed to removing fixed ignores): propose, don't do.
