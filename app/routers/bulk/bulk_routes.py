# Copyright 2021 Schlumberger
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Request, status, Body

from app.model.osdu_record_id import split_record_id_version
from app.context import Context, get_ctx
from app.utils import OpenApiHandler

from app.routers.ddms_v3.ddms_v3_utils import DMSV3RouterUtils
from app.routers.common_parameters import (REQUEST_DATA_BODY_SCHEMA,
                                           REQUIRED_ROLES_READ,
                                           REQUIRED_ROLES_WRITE,
                                           json_orient_parameter,
                                           read_bulk_accept_type,
                                           write_bulk_content_type,
                                           response_404,
                                           response_409,
                                           response_412,
                                           BULK_READ_NOTE,
                                           BULK_WRITE_NOTE)

from app.routers.dependency.bulk_dependencies import get_bulk_id_access, BulkIdAccess, get_data_parameters
from app.routers.bulk.utils import get_df_validation_func, set_bulk_field_and_send_record, get_data_consistency_checks

# imports for session manipulation
from app.bulk_persistence import (
    SessionException,
    SessionState,
    SessionUpdateMode,
    SessionInternal,
    CommitSessionResponse,
)

from app.routers.sessions import (
    UpdateSessionState,
    UpdateSessionStateValue,
    WithSessionStorages,
    get_session_dependencies,
)

# imports from bulk persistence
from app.bulk_persistence import (DataFrameValidationFunc,
                                  JSONOrient,
                                  MimeType,
                                  trace_dataframe_attributes, trace_attributes_root_span,
                                  BulkError, BulkRecordNotFound,
                                  DataConsistencyChecks,
                                  GetDataParams,
                                  DataframeBasicDescribe,
                                  )

from ..record_utils import fetch_record
from ..dependency import FetchRecordPartialDependency, FetchRecordDependency, GetRecordFunction
from ..common_parameters import sessions_body_examples, successful_get_bulk_data_responses_examples
from app.routers.dependency.bulk_dependencies import BulkIO, get_bulk_io
from app.bulk_persistence.constants import READ_MAX_COLUMNS_COUNT
from app.helper.logger import get_logger

router = APIRouter()  # router dedicated to bulk APIs

OPERATION_IDS = {"record_data": "write_record_data",
                 "chunk_data": "post_chunk_data"}


@OpenApiHandler.set(operation_id=OPERATION_IDS["record_data"], request_body=REQUEST_DATA_BODY_SCHEMA)
@router.post(
    '/{record_id}/data',
    summary='Writes data as a whole bulk, creates a new version.',
    description="""
Writes data to the associated record. It creates a new version.
Payload is expected to contain the entire bulk which will replace as latest version
any previous bulk. Previous bulk versions are accessible via the get bulk data version API.
Support JSON and Parquet format ('Content_Type' must be set accordingly).
Support http chunked encoding transfer.
"""
    + REQUIRED_ROLES_WRITE
    + BULK_WRITE_NOTE,
    operation_id=OPERATION_IDS["record_data"],
    responses={
            404: {},
            200: {}
        })
async def post_data(record_id: str,
                    request: Request,
                    content_type: MimeType = Depends(write_bulk_content_type),
                    ctx: Context = Depends(get_ctx),
                    bulk_io: BulkIO = Depends(get_bulk_io),
                    df_validation_func: DataFrameValidationFunc = Depends(get_df_validation_func),
                    consistency_checks: DataConsistencyChecks = Depends(get_data_consistency_checks),
                    bulk_uri_access: BulkIdAccess = Depends(get_bulk_id_access),
                    get_record: GetRecordFunction = Depends(FetchRecordDependency()),
                    ):
    """ Handle a post data outside a session. The given bulk will fully replace any existing one """
    record = await get_record(record_id, None)
    DMSV3RouterUtils.raise_if_not_osdu_right_entity_kind(record, request.state)

    # process and store the data
    try:
        bulk_id, basic_describe = await bulk_io.write_bulk(
            ctx,
            data=request.stream(),
            content_type=content_type,
            df_validator_func=df_validation_func,
            consistency_checks=consistency_checks,
            record=record)
    except BulkError as ex:
        get_logger().exception(f"Bulk write failed: {ex}")
        ex.raise_as_http()

    trace_dataframe_attributes(basic_describe)

    # update record
    update_record_response = await set_bulk_field_and_send_record(ctx=ctx,
                                                                  bulk_id=bulk_id,
                                                                  record=record,
                                                                  bulk_uri_access=bulk_uri_access)

    return update_record_response
    # TODO proposal: adding basic describe of data that has been stored
    # return PostDataResponse(**update_record_response.dict(exclude_unset=True, by_alias=True), dataStat=basic_describe)


@OpenApiHandler.set(operation_id=OPERATION_IDS["chunk_data"], request_body=REQUEST_DATA_BODY_SCHEMA)
@router.post(
    "/{record_id}/sessions/{session_id}/data",
    summary="Send a data chunk. Session must be complete/commit once all chunks are sent.",
    description="Send a data chunk. Session must be complete/commit once all chunks are sent. "
                "This will create a new and single version aggregating all and previous bulk."
                "Support JSON and Parquet format ('Content_Type' must be set accordingly). "
                "Support http chunked encoding."
    + REQUIRED_ROLES_WRITE,
    operation_id=OPERATION_IDS["chunk_data"],
    response_model=DataframeBasicDescribe,
    responses={
        400: {"description": "Record not found"},
        **response_404
    }
)
async def post_chunk_data(record_id: str,
                          session_id: UUID,
                          request: Request,
                          content_type: MimeType = Depends(write_bulk_content_type),
                          with_session: WithSessionStorages = Depends(get_session_dependencies),
                          bulk_io: BulkIO = Depends(get_bulk_io),
                          df_validation_func: DataFrameValidationFunc = Depends(get_df_validation_func),
                          ) -> DataframeBasicDescribe:
    record = await fetch_record(get_ctx(), record_id)
    DMSV3RouterUtils.raise_if_not_osdu_right_entity_kind(record, request.state)

    # fetch the session
    i_session = await with_session.get_session(record_id, session_id)
    if i_session.session.state != SessionState.Open:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Session cannot accept data, state={i_session.session.state}")

    reference_curve = i_session.session.get_meta_value("reference_curve")

    # process and store the data chunk
    try:
        basic_describe = await bulk_io.write_chunk(
            get_ctx(),
            request.stream(),
            content_type,
            df_validation_func,
            record_id,
            i_session.session.id,
            reference_curve
        )

        trace_dataframe_attributes(basic_describe)
        return basic_describe

    except BulkError as ex:
        get_logger().exception(f"Bulk write chunk failed: {ex}")
        ex.raise_as_http()


# TODO: set bulk config when configuration is reloaded from environment
GET_DATA_DESCRIPTION = f"""
Multiple media types response are available ("application/json", "application/x-parquet").  
The desired format can be specify in the "Accept" header, default is Parquet.  

When bulk statistics are requested using __describe__ query parameter, the response is always provided in JSON.  
The requested columns must not exceed {READ_MAX_COLUMNS_COUNT}. 
The query parameter __curves__ can be use to limit the number of columns.  
"""


@router.get(
    '/{record_id}/versions/{version}/data',
    summary='Returns data of the specified version.',
    description='Returns the data of a specific version according to the specified query parameters.'
    + GET_DATA_DESCRIPTION
    + REQUIRED_ROLES_READ
    + BULK_READ_NOTE,
    # response_model=RecordData,
    responses={
        404: {},
        200: successful_get_bulk_data_responses_examples
    }
)
async def get_data_version(
    record_id: str, version: int,
    request: Request,
    data_param: GetDataParams = Depends(get_data_parameters),
    accept_type: MimeType = Depends(read_bulk_accept_type),
    orient: JSONOrient = Depends(json_orient_parameter),
    bulk_io: BulkIO = Depends(get_bulk_io),
    bulk_uri_access: BulkIdAccess = Depends(get_bulk_id_access),
    get_record: GetRecordFunction = Depends(FetchRecordPartialDependency())
):
    record = await get_record(record_id, version)
    DMSV3RouterUtils.raise_if_not_osdu_right_entity_kind(record, request.state)
    try:
        bulk_uri = bulk_uri_access.get_bulk_uri(record=record)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                            detail='Record contains an invalid bulk URI')

    try:
        if not bulk_uri.is_valid():
            raise BulkRecordNotFound(record_id=record_id, bulk_id=None)

        return await bulk_io.read_data(get_ctx(), record_id, bulk_uri, data_param, accept_type, orient)

    except BulkError as ex:
        get_logger().exception(f"Bulk read failed: {ex}")
        ex.raise_as_http()


@router.get(
    "/{record_id}/data",
    summary='Returns the data according to the specified query parameters.',
    description='Returns the data according to the specified query parameters.'
                + GET_DATA_DESCRIPTION
                + REQUIRED_ROLES_READ
                + BULK_READ_NOTE,
    # response_model=Union[RecordData, Dict],
    responses={
        404: {},
        200: successful_get_bulk_data_responses_examples
    }
)
async def get_data(
    record_id: str,
    request: Request,
    ctrl_p: GetDataParams = Depends(get_data_parameters),
    accept_type: MimeType = Depends(read_bulk_accept_type),
    orient: JSONOrient = Depends(json_orient_parameter),
    bulk_io: BulkIO = Depends(get_bulk_io),
    bulk_uri_access: BulkIdAccess = Depends(get_bulk_id_access),
    get_record: GetRecordFunction = Depends(FetchRecordPartialDependency())
):
    return await get_data_version(record_id,
                                  None,
                                  request,
                                  ctrl_p,
                                  accept_type,
                                  orient,
                                  bulk_io,
                                  bulk_uri_access,
                                  get_record)


@router.patch(
    "/{record_id}/sessions/{session_id}",
    summary='Update a session, either commit or abandon.',
    description="""Either validates the session' bulk data, a new version of record will be created with data sent
                within the session. Either abandon the session, and let record unchanged.  
                Note: bulk data consistency check will be run when committing bulk data.""",
    responses={**response_404, **response_409, **response_412},
    response_model=CommitSessionResponse
)
async def complete_session(
    record_id: str,
    session_id: UUID,
    request: Request,
    ctx: Context = Depends(get_ctx),
    update_request: UpdateSessionState = Body(..., openapi_examples=sessions_body_examples),
    with_session: WithSessionStorages = Depends(get_session_dependencies),
    bulk_io: BulkIO = Depends(get_bulk_io),
    bulk_uri_access: BulkIdAccess = Depends(get_bulk_id_access),
    consistency_checks: DataConsistencyChecks = Depends(get_data_consistency_checks),
) -> CommitSessionResponse:
    tenant = with_session.tenant
    sessions_storage = with_session.sessions_storage

    try:
        # --------  SESSION COMMIT SEQUENCE -----------------------
        if update_request.state == UpdateSessionStateValue.Commit:
            async with sessions_storage.initiate_commit(tenant, record_id, session_id) as commit_guard:
                # get the session if some information is needed
                i_session = commit_guard.session
                _internal = i_session.internal  # <=  contains details, may be irrelevant or not needed

                trace_attributes_root_span({'session-mode': i_session.session.mode})

                record = await fetch_record(ctx, record_id, i_session.session.fromVersion)
                DMSV3RouterUtils.raise_if_not_osdu_right_entity_kind(record, request.state)
                previous_bulk_uri = None

                if i_session.session.mode == SessionUpdateMode.Update:
                    try:
                        previous_bulk_uri = bulk_uri_access.get_bulk_uri(record)
                    except ValueError:
                        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                                            detail=f'Record with version {i_session.session.fromVersion} from which '
                                                   f'update contains an invalid bulk URI')

                reference_curve = consistency_checks.get_reference_curve(record)
                new_bulk_id = await bulk_io.write_complete_session(ctx,
                                                                   consistency_checks,
                                                                   record,
                                                                   i_session.session,
                                                                   previous_bulk_uri,
                                                                   reference_curve)

                is_extended_load_completed = i_session.session.meta.get("extendedLoadCompleted", "").lower() \
                    if i_session.session.meta else None
                if "IsExtendedLoad" in record.data and is_extended_load_completed == "true":
                    record.data["IsExtendedLoad"] = False

                # ==============>
                # ==============> UPDATE META DATA HERE (baseDepth, ...) <==============
                # ==============>
                new_record = await set_bulk_field_and_send_record(ctx, new_bulk_id, record, bulk_uri_access)

            i_session = commit_guard.session
            i_session.session.meta = i_session.session.meta or {}

            _, updated_version = split_record_id_version(new_record.record_id_versions[0])
            if updated_version is None:
                raise RuntimeError(f"{new_record.record_id_versions[0]} is not valid.")

            response = CommitSessionResponse(
                **i_session.session.model_dump(exclude_unset=True, by_alias=True),
                version=updated_version
            )

            return response

        # --------  SESSION ABANDON SEQUENCE ----------------------
        if update_request.state == UpdateSessionStateValue.Abandon:
            record = await fetch_record(ctx, record_id)
            DMSV3RouterUtils.raise_if_not_osdu_right_entity_kind(record, request.state)
            async with sessions_storage.initiate_abandon(tenant, record_id, session_id) as abandon_guard:
                # get the session if some information is needed
                i_session: SessionInternal = abandon_guard.session
                internal = i_session.internal  # <=  contains details, may be irrelevant or not needed

                # ==============>
                # ==============> ADD ABANDON CODE HERE <==============
                # ==============>

            return CommitSessionResponse(
                **abandon_guard.session.session.model_dump(exclude_unset=True, by_alias=True)
            )

    except SessionException as ex:
        ex.raise_as_http()
    except BulkError as ex:
        get_logger().exception(f"Bulk complete session failed: {ex}")
        ex.raise_as_http()
