from fastapi import Request

# DMSV3RouterUtils moved to app.routers.record_validation; re-exported here so existing imports keep working.
from app.routers.record_validation import DMSV3RouterUtils, entity_names  # noqa: F401

__all__ = ["DMSV3RouterUtils", "entity_names", "get_api_config"]


def get_api_config(request: Request):
    if not getattr(request.state, "api_config", None):
        raise RuntimeError("api_config dependency is not defined")
    return request.state.api_config
