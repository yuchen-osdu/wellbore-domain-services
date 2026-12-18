"""Moved to app.routers.dependency.bulk_dependencies; re-exported here so existing imports keep working."""
from app.routers.dependency.bulk_dependencies import (  # noqa: F401
    BULK_URI_FIELD,
    EARLIEST_KIND_VERSION_INCLUDING_DDMSDATASETS,
    BulkIdAccess,
    BulkIO,
    BulkURI,
    GetDataParams,
    LogBulkIdAccess,
    OsduBulkIdAccess,
    get_bulk_id_access,
    get_bulk_io,
    get_data_parameters,
    set_log_bulk_id_access,
    set_osdu_bulk_id_access,
)

__all__ = [
    "BULK_URI_FIELD",
    "EARLIEST_KIND_VERSION_INCLUDING_DDMSDATASETS",
    "BulkIdAccess",
    "BulkIO",
    "BulkURI",
    "GetDataParams",
    "LogBulkIdAccess",
    "OsduBulkIdAccess",
    "get_bulk_id_access",
    "get_bulk_io",
    "get_data_parameters",
    "set_log_bulk_id_access",
    "set_osdu_bulk_id_access",
]
