"""The old import path is kept as a re-export until backlog item S10 in AGENTS.md removes it."""

from app.routers.bulk import bulk_routes_dependencies as old_path
from app.routers.dependency import bulk_dependencies as new_path


def test_old_path_re_exports_the_same_objects():
    assert old_path.__all__
    for name in old_path.__all__:
        assert getattr(old_path, name) is getattr(new_path, name), name
