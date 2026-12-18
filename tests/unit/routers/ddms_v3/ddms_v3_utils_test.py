"""DMSV3RouterUtils stays importable from its old path until backlog item S10 in AGENTS.md removes the re-export."""

from app.routers import record_validation
from app.routers.ddms_v3 import ddms_v3_utils


def test_old_path_re_exports_the_same_objects():
    assert ddms_v3_utils.DMSV3RouterUtils is record_validation.DMSV3RouterUtils
    assert ddms_v3_utils.entity_names is record_validation.entity_names
