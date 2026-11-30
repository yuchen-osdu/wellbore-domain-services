from io import BytesIO, StringIO
import math
import uuid
from unittest import mock

from httpx import AsyncClient
import numpy as np
import pandas as pd
from numpy.random import default_rng
from pandas.testing import assert_frame_equal
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from tests.unit.generate_data import generate_df

from app.bulk_persistence import (
    SessionState,
    SessionUpdateMode,
)
from app.bulk_persistence.traces import TracingMode
from app.bulk_persistence.constants import READ_MAX_COLUMNS_COUNT, WRITE_MAX_COLUMNS_COUNT

pytestmark = [pytest.mark.slow, pytest.mark.chunking]

Definitions = {
    'WellLog': {
        'api_version': 'v3',
        'base_url': '/ddms/v3/welllogs',
        'chunking_url': '/ddms/v3/welllogs',
        'kind': 'osdu:wks:work-product-component--WellLog:1.1.0',
        'record_data': {
            "WellboreID": "namespace:master-data--Wellbore:SomeUniqueWellboreID:",
            "Curves": [{"CurveID": "MD"}, {"CurveID": "X"}],
            "ExtensionProperties": {"my_test_extension": 42},
        }
    },

    'WellboreTrajectory': {
        'api_version': 'v3',
        'base_url': '/ddms/v3/wellboretrajectories',
        'chunking_url': '/ddms/v3/wellboretrajectories',
        'kind': 'osdu:wks:work-product-component--WellboreTrajectory:1.0.0',
        'record_data': {
            "WellboreID": "namespace:master-data--Wellbore:SomeUniqueWellboreID:",
            "TopDepthMeasuredDepth": 12345.6,
            "BaseDepthMeasuredDepth": 12345.6,
            "VerticalMeasurement": {"VerticalMeasurement": 12345.6}
        }
    },
    'PPFGDataset': {
        'api_version': 'v3',
        'base_url': '/ddms/v3/ppfgdataset',
        'chunking_url': '/ddms/v3/ppfgdataset',
        'kind': 'osdu:wks:work-product-component--PPFGDataset:1.2.0',
        'record_data': {
            "WellboreID": "namespace:master-data--Wellbore:SomeUniqueWellboreID:",
            "ReferenceWellTrajectoryID": "namespace:work-product-component--WellboreTrajectory:WellboreTrajectory-911bb71f-06ab-4deb-8e68-b8c9229dc76b:",
            "ContextTypeID": "namespace:reference-data--PPFGContextType:InterpretationPreDrill:",
            "Curves": [{"CurveID": "MD"}, {"CurveID": "X"}]
        }
    },
    'WellPressureTestRawMeasurement': {
        'api_version': 'v3',
        'base_url': '/ddms/v3/wellpressuretestrawmeasurement',
        'chunking_url': '/ddms/v3/wellpressuretestrawmeasurement',
        'kind': 'osdu:wks:work-product-component--WellPressureTestRawMeasurement:1.1.0',
        'record_data': {
            "WellPressureTestAcquisitionJobID" : "namespace:master-data--WellPressureTestAcquisitionJob:SomeUniqueWellPressureTestAcquisitionJobID:",
            "WellPressureTestAcquisitionRunIdentifier": 2,
            "Curves": [{"CurveID": "MD"}, {"CurveID": "X"}]
        }
    }
}

EntityTypeParams = ['WellLog', 'WellboreTrajectory', 'PPFGDataset','WellPressureTestRawMeasurement']

def _create_df_from_response(response):
    content_type = response.headers.get('content-type')
    if content_type == 'application/x-parquet':
        return pd.read_parquet(BytesIO(response.content))
    elif content_type == 'application/json':
        return pd.read_json(BytesIO(response.content), dtype=True, orient='split', convert_axes=False).replace("NaN", np.nan)
    else:
        raise ValueError(f"Unknown content-type: '{content_type}'")


def _df_to_format(df, data_format):
    if 'parquet' in data_format:
        return df.to_parquet(engine="pyarrow")
    elif 'json' in data_format:
        return df.to_json(orient='split', date_format='iso')
    else:
        raise ValueError(f"Unknown content-type: '{data_format}'")


async def _create_record(client: AsyncClient, entity_type, header, *, return_version=False, is_extended_load=False):
    entity_def = Definitions[entity_type]
    create_url = entity_def['base_url']
    kind = entity_def['kind']
    record_data = dict(entity_def['record_data'])

    record = {
        "kind": kind,
        "acl": {
            "viewers": ["data.default.viewers@opendes.enterprisedata.cloud.slb-ds.com"],
            "owners": ["data.default.owners@opendes.enterprisedata.cloud.slb-ds.com"]
        },
        "legal": {
            "legaltags": ["opendes-storage-1602183747123"],
            "otherRelevantDataCountries": ["US"],
        },
        'version': 0,
        "data": record_data
    }

    # Set to True field "IsExtendedLoad" in record. Valid only for WellLog and WellboreTrajectories
    if is_extended_load:
        record["data"]["IsExtendedLoad"] = True

    response = await client.post(create_url, json=[record], headers=header)
    assert response.status_code == 200, response.text
    response_data = response.json()
    record_id = response_data["recordIds"][0]
    if return_version:
        return record_id, response_data['recordIdVersions'][0].split(':')[-1]
    return record_id



def _cast_datetime_to_datetime64_ns(result_df):
    """  if datetime is detected, cast data column as datetime to ensure date values are valid  """
    for name, _col in result_df.items():
        if name.startswith('date'):
            result_df[name] = result_df[name].astype('datetime64[ns]')

    return result_df


@pytest.fixture()
def test_app_without_consistency_client(testing_app_local_chunking_no_consistency):
    _, client = testing_app_local_chunking_no_consistency
    yield client


@pytest.mark.anyio
async def test_post_data_merge_extension_properties(test_app_without_consistency_client, local_partition_header):
    client = test_app_without_consistency_client
    record_id = await _create_record(client, "WellLog", local_partition_header)
    chunking_url = Definitions["WellLog"]['chunking_url']

    df = generate_df(['MD'], range(10))
    data_to_send = df.to_json(orient='split', date_format='iso')
    headers = {'content-type': 'application/json', **local_partition_header}

    write_response = await client.post(f'{chunking_url}/{record_id}/data', content=data_to_send, headers=headers)
    assert write_response.status_code == 200

    get_response = await client.get(f'{chunking_url}/{record_id}', headers=local_partition_header)
    assert get_response.status_code == 200

    expected = Definitions["WellLog"]["record_data"]["ExtensionProperties"].copy()

    expected["wdms"] = get_response.json()["data"]["ExtensionProperties"]["wdms"]

    assert get_response.json()["data"]["ExtensionProperties"] == expected


def assert_dataframe_equal(left_df, right_df):
    assert left_df.index.dtype == right_df.index.dtype
    assert left_df.shape == right_df.shape
    pd.testing.assert_frame_equal(left_df, right_df,
                                  check_dtype=False,
                                  check_column_type=False,
                                  check_datetimelike_compat=True,

                                  # because internal of index name that may be different but its internal mechanism only
                                  check_names=False
                                  )


@pytest.mark.parametrize("entity_type", EntityTypeParams)
@pytest.mark.parametrize("content_type_header,create_func", [
    ('application/x-parquet', lambda df: df.to_parquet(engine="pyarrow")),
    ('application/json', lambda df: df.to_json(orient='split', date_format='iso')),
])
@pytest.mark.parametrize("accept_content", [
    'application/x-parquet',
    'application/json',
])
@pytest.mark.parametrize("columns", [
    ['MD', 'X'],
    ['float_MD', 'float_X'],
    ['str_MD', 'str_X'],
    ['date_MD', 'date_X'],
    ['MD', 'date_X', 'float_X', 'str_X']
])
@pytest.mark.anyio
async def test_send_all_data_once(test_app_without_consistency_client,
                                  local_partition_header,
                                  entity_type,
                                  columns,
                                  content_type_header,
                                  create_func,
                                  accept_content):
    client = test_app_without_consistency_client
    record_id = await _create_record(client, entity_type, local_partition_header)
    chunking_url = Definitions[entity_type]['chunking_url']

    initial_data_df = generate_df(columns, range(5, 13))
    data_to_send = create_func(initial_data_df)
    headers = {'content-type': content_type_header, **local_partition_header}

    get_response_no_data = await client.get(f'{chunking_url}/{record_id}/data', headers=headers)
    assert get_response_no_data.status_code == 404

    write_response = await client.post(f'{chunking_url}/{record_id}/data', content=data_to_send, headers=headers)
    assert write_response.status_code == 200

    get_response = await client.get(f'{chunking_url}/{record_id}/data',
                                    headers={'accept': accept_content, **local_partition_header})
    assert get_response.status_code == 200
    result_df = _create_df_from_response(get_response)

    if content_type_header.endswith('parquet') and not accept_content.endswith('parquet'):
        result_df = _cast_datetime_to_datetime64_ns(result_df)

    if content_type_header.endswith('json'):
        initial_data_df = pd.read_json(StringIO(data_to_send), orient='split')

    assert_dataframe_equal(initial_data_df, result_df)


@pytest.mark.parametrize("entity_type", EntityTypeParams)
@pytest.mark.parametrize("content_type_header, create_func", [
    ('application/x-parquet', lambda df: df.to_parquet(engine="pyarrow")),
    ('application/json', lambda df: df.to_json(orient='split', date_format='iso')),
])
@pytest.mark.parametrize("accept_content", [
    'application/x-parquet',
    'application/json',
])
@pytest.mark.parametrize("columns", [
    ['float_MD', 'float_X'],
    ['str_MD', 'str_X'],
    ['date_MD', 'date_X'],
    ['TVD', 'float_X', 'str_X', 'date_X'],
    ['MD', 'X'],
    ['MD', 'float_X'],
    ['MD', 'str_MD'],

    # BELOW test cases FAIL with UPDATE mode:
    # => If adding new column Date/String not starting at first index AND override an existing column
    # ['MD', 'date_X'],
    # ['MD', 'float_X', 'str_X', 'date_X'],
])
@pytest.mark.parametrize("session_mode", [
    'overwrite',
    'update',
])
@pytest.mark.anyio
async def test_overwrite_data_by_chunk_append(test_app_without_consistency_client,
                                              local_partition_header,
                                              entity_type, columns,
                                              content_type_header, create_func,
                                              accept_content, session_mode):
    """ Create session, append chunking with consecutive index, validate session """

    client = test_app_without_consistency_client
    record_id = await _create_record(client, entity_type, local_partition_header)
    chunking_url = Definitions[entity_type]['chunking_url']
    headers = {'Content-Type': 'application/json', **local_partition_header}
    initial_df = generate_df(['MD', 'X'], range(5))

    write_response = await client.post(f'{chunking_url}/{record_id}/data',
                                 content=initial_df.to_json(orient='split', date_format='iso'),
                                 headers=headers)

    assert write_response.status_code == 200
    get_response = await client.get(f'{chunking_url}/{record_id}/data', headers=local_partition_header)
    assert get_response.status_code == 200
    initial_bulk_data = _create_df_from_response(get_response)
    assert initial_bulk_data.shape == initial_df.shape, "existing bulk data should not be empty"

    data_format = 'json' if content_type_header.endswith('json') else 'parquet'
    chunk_dfs = await _create_chunks(client, local_partition_header,
                                     entity_type, record_id=record_id, session_mode=session_mode,
                                     data_format=data_format,
                                     cols_ranges=[(columns, range(5, 10)), (columns, range(10, 15))])

    get_response = await client.get(f'{chunking_url}/{record_id}/data',
                                    headers={'accept': accept_content, **local_partition_header})
    assert get_response.status_code == 200
    df = _create_df_from_response(get_response)

    if session_mode == 'update':
        chunk_dfs.insert(0, initial_df)

    expected = pd.concat(chunk_dfs, axis=0)
    df = _cast_datetime_to_datetime64_ns(df)

    sorted_columns = sorted(columns)
    df = df[sorted_columns]
    expected = expected[sorted_columns]
    pd.testing.assert_frame_equal(df, expected,
                                  check_dtype=False,
                                  check_column_type=False,
                                  check_datetimelike_compat=True,
                                  )


async def _send_chunk(client, url, header, chunk_df, data_format):
    if 'json' in data_format:
        headers = {'Content-Type': 'application/json', **header}
    elif 'parquet' in data_format:
        headers = {'content-type': 'application/x-parquet', **header}
    else:
        raise ValueError(f"Unknown content-type: '{data_format}'")

    chunk_response = await client.post(url, content=_df_to_format(chunk_df, data_format), headers=headers)
    if chunk_response.status_code != 200:
        print(f"Failed to send chunk: {chunk_response.status_code}, {chunk_response.text}")
    assert chunk_response.status_code == 200


async def _create_chunks(client, header, entity_type, cols_ranges, record_id, session_mode='update', data_format='json', json_kwargs = None):
    """ Create session, add chunks with given columns and index, validate the session """
    json_kwargs = {} if json_kwargs is None else json_kwargs
    chunking_url = Definitions[entity_type]["chunking_url"]
    json_body = {
        **{'mode': session_mode},
        **json_kwargs
    }

    session_response = await client.post(f'{chunking_url}/{record_id}/sessions', json=json_body, headers=header)
    assert session_response.status_code == 200
    session_data = session_response.json()
    assert 'id' in session_data
    session_id = session_data['id']
    created_dfs = []

    for columns, ranges in cols_ranges:
        chunk_df = generate_df(columns, ranges)
        created_dfs.append(chunk_df)

        await _send_chunk(client, f'{chunking_url}/{record_id}/sessions/{session_id}/data', header, chunk_df, data_format)

    commit_response = await client.patch(f'{chunking_url}/{record_id}/sessions/{session_id}',
                                         json={'state': 'commit'}, headers=header)
    assert commit_response.status_code == 200
    assert commit_response.json()['state'] == SessionState.Committed
    assert commit_response.json()['version']
    return created_dfs


@pytest.fixture
def guard_enable_fast_track_config(local_dev_config):
    before_value = local_dev_config.enable_read_fast_track.value
    yield local_dev_config
    local_dev_config.enable_read_fast_track.value = before_value


enable_fast_track_params = [pytest.param(True, id="fast_track_enabled"), pytest.param(False, id="fast_track_disabled")]


@pytest.mark.parametrize("entity_type", EntityTypeParams)
@pytest.mark.parametrize("data_format", ['parquet', 'json'])
@pytest.mark.parametrize("enable_fast_track", enable_fast_track_params)
@pytest.mark.anyio
async def test_add_curve_by_chunk_different_cols(test_app_without_consistency_client,
                                                 local_partition_header,
                                                 guard_enable_fast_track_config,
                                                 entity_type, data_format,
                                                 enable_fast_track):
    """ Create session, append chunking with consecutive index, validate session """
    guard_enable_fast_track_config.enable_read_fast_track.value = enable_fast_track
    client = test_app_without_consistency_client
    record_id = await _create_record(client, entity_type, local_partition_header)
    chunking_url = Definitions[entity_type]['chunking_url']

    await _create_chunks(client, local_partition_header, entity_type,
                   record_id=record_id,
                   data_format=data_format,
                   cols_ranges=[(['MD', 'X'], range(5, 20)),
                                (['Y'], range(5, 20)),
                                (['Z'], range(5, 20))])

    data_response = await client.get(f'{chunking_url}/{record_id}/data',
                                     headers={'accept': 'application/x-parquet', **local_partition_header})
    assert data_response.status_code == 200
    with_new_col = _create_df_from_response(data_response)
    # with_new_col = pd.DataFrame.from_dict(data_response.json())
    assert sorted(with_new_col.columns) == ['MD', 'X', 'Y', 'Z']
    assert with_new_col.shape == (15, 4)


@pytest.mark.parametrize("entity_type", EntityTypeParams)
@pytest.mark.parametrize("data_format", ['parquet', 'json'])
@pytest.mark.parametrize("accept_content", [
    'application/x-parquet',
    'application/json',
])
@pytest.mark.anyio
async def test_add_curve_by_chunk_same_cols(test_app_without_consistency_client,
                                            local_partition_header,
                                            entity_type, data_format,
                                            accept_content):
    """ Create session, append chunking with consecutive index, validate session """

    client = test_app_without_consistency_client
    record_id = await _create_record(client, entity_type, local_partition_header)
    chunking_url = Definitions[entity_type]['chunking_url']

    await _create_chunks(client, local_partition_header, entity_type, record_id=record_id, data_format=data_format,
                   cols_ranges=[(['X'], range(10)),
                                (['X'], range(10, 20)),
                                (['X'], range(20, 30))])

    data_response = await client.get(f'{chunking_url}/{record_id}/data',
                                     headers={'accept': accept_content, **local_partition_header})
    assert data_response.status_code == 200
    with_new_col = _create_df_from_response(data_response)
    if accept_content == 'application/json':
        with_new_col.sort_index(inplace=True)  # TODO need to be investigate. Why the index is mixed up

    assert list(with_new_col.columns) == ['X']
    assert with_new_col.shape == (30, 1)
    assert with_new_col.index[0] == 0
    assert with_new_col.index[-1] == 29


@pytest.mark.parametrize("entity_type", EntityTypeParams)
@pytest.mark.anyio
async def test_add_curve_by_chunk_same_cols_overlapped_index(test_app_without_consistency_client,
                                                             local_partition_header,
                                                             entity_type):
    """ Create session, append chunking with consecutive index, validate session """

    client = test_app_without_consistency_client
    record_id = await _create_record(client, entity_type, local_partition_header)
    chunking_url = Definitions[entity_type]['chunking_url']

    chunk_dfs = await _create_chunks(client, local_partition_header, entity_type, record_id=record_id,
                               cols_ranges=[(['MD', 'X'], range(20)),
                                            (['MD', 'X'], range(10, 30)),
                                            (['MD', 'X'], range(25, 40))])

    get_response = await client.get(f'{chunking_url}/{record_id}/data',
                                    headers={'accept': 'application/x-parquet', **local_partition_header})
    assert get_response.status_code == 200
    result_df = _create_df_from_response(get_response)

    chunk_1, chunk_2, chunk_3 = chunk_dfs
    assert result_df.loc[0:9].compare(chunk_1.loc[0:9]).empty
    # TODO: investigate why this assertion fails
    #assert result_df.loc[10:24].compare(chunk_2.loc[10:24]).empty
    #assert result_df.loc[25:40].compare(chunk_3.loc[25:40]).empty


@pytest.mark.parametrize("entity_type", EntityTypeParams)
@pytest.mark.anyio
async def test_add_curve_by_chunk_overlap_different_cols(test_app_without_consistency_client,
                                                         local_partition_header,
                                                         entity_type):
    """ Create session, append chunking with consecutive index, validate session """

    client = test_app_without_consistency_client
    record_id = await _create_record(client, entity_type, local_partition_header)
    chunking_url = Definitions[entity_type]['chunking_url']

    await _create_chunks(client, local_partition_header,
                         entity_type, record_id=record_id, cols_ranges=[(['MD', 'A'], range(5, 10)),
                                                                          (['B'], range(8)),  # overlap left side
                                                                          (['C'], range(8, 15)),  # overlap left side
                                                                          (['D'], range(6, 8)),  # within
                                                                          (['E'], range(15)),  # overlap both side
                                                                          ])

    data_response = await client.get(f'{chunking_url}/{record_id}/data?orient=columns',
                                     headers={'Accept': 'application/json', **local_partition_header})
    assert data_response.status_code == 200
    with_new_col = pd.DataFrame.from_dict(data_response.json())
    assert sorted(with_new_col.columns) == ['A', 'B', 'C', 'D', 'E', 'MD']
    assert with_new_col.shape == (15, 6)


@pytest.mark.parametrize("entity_type", EntityTypeParams)
@pytest.mark.anyio
async def test_abandon_session_with_data_push_data_again(test_app_without_consistency_client,
                                                         local_partition_header,
                                                         entity_type):
    """ Create session, append chunking with consecutive index, abort sessions """
    client = test_app_without_consistency_client
    record_id = await _create_record(client, entity_type, local_partition_header)
    chunking_url = Definitions[entity_type]['chunking_url']

    session_response = await client.post(f'{chunking_url}/{record_id}/sessions',
                                         json={'mode': 'update'},
                                         headers=local_partition_header)
    assert session_response.status_code == 200
    session_id = session_response.json()['id']

    chunk_1 = generate_df(['MD', 'X'], range(5, 10))
    await client.post(f'{chunking_url}/{record_id}/sessions/{session_id}/data',
                content=chunk_1.to_json(orient='split'),
                headers={'Content-Type': 'application/json', **local_partition_header})

    abort_session_response = await client.patch(f'{chunking_url}/{record_id}/sessions/{session_id}',
                                                json={'state': 'abandon'},
                                                headers=local_partition_header)
    assert abort_session_response.status_code == 200
    assert abort_session_response.json()['state'] == SessionState.Abandoned
    assert abort_session_response.json()['version'] == None

    chunk_2 = generate_df(['MD', 'X'], range(11, 20))
    chunk2_response = await client.post(f'{chunking_url}/{record_id}/sessions/{session_id}/data',
                                  content=chunk_2.to_json(orient='split'),
                                  headers={'Content-Type': 'application/json', **local_partition_header})
    assert chunk2_response.status_code == 400


@pytest.mark.parametrize("entity_type", EntityTypeParams)
@pytest.mark.anyio
async def test_abandon_no_data_session(test_app_without_consistency_client,
                                       local_partition_header,
                                       entity_type):
    """ Create session, append chunking with overlapped index, validate session """
    client = test_app_without_consistency_client
    record_id = await _create_record(client, entity_type, local_partition_header)
    chunking_url = Definitions[entity_type]['chunking_url']

    sessions_id = uuid.uuid4()
    commit_unknown_session_response = await client.patch(f'{chunking_url}/{record_id}/sessions/{sessions_id}',
                                                         json={'state': 'commit'},
                                                         headers=local_partition_header)
    assert commit_unknown_session_response.status_code == 404

    session_response = await client.post(f'{chunking_url}/{record_id}/sessions',
                                         json={'mode': 'update'},
                                         headers=local_partition_header)
    assert session_response.status_code == 200
    session_id = session_response.json()['id']

    commit_response = await client.patch(f'{chunking_url}/{record_id}/sessions/{session_id}',
                                         json={'state': 'abandon'},
                                         headers=local_partition_header)
    assert commit_response.status_code == 200


@pytest.mark.parametrize("entity_type", EntityTypeParams)
@pytest.mark.anyio
async def test_session_commit_no_data(test_app_without_consistency_client,
                                      local_partition_header,
                                      entity_type):
    """ Create session, append chunking with overlapped index, validate session """
    client = test_app_without_consistency_client
    record_id = await _create_record(client, entity_type, local_partition_header)
    chunking_url = Definitions[entity_type]['chunking_url']

    session_response = await client.post(f'{chunking_url}/{record_id}/sessions',
                                         json={'mode': 'update'},
                                         headers=local_partition_header)
    assert session_response.status_code == 200
    session_id = session_response.json()['id']

    commit_response = await client.patch(f'{chunking_url}/{record_id}/sessions/{session_id}',
                                         json={'state': 'commit'},
                                         headers=local_partition_header)
    assert commit_response.status_code == 422  # todo: expected behavior ?


@pytest.mark.parametrize("entity_type", EntityTypeParams)
@pytest.mark.anyio
async def test_session_double_abandon(test_app_without_consistency_client,
                                      local_partition_header,
                                      entity_type):
    """ Create session, append chunking with overlapped index, validate session """
    client = test_app_without_consistency_client
    record_id = await _create_record(client, entity_type, local_partition_header)
    chunking_url = Definitions[entity_type]['chunking_url']

    session_response = await client.post(f'{chunking_url}/{record_id}/sessions',
                                         json={'mode': 'update'},
                                         headers=local_partition_header)
    assert session_response.status_code == 200
    session_id = session_response.json()['id']

    abort_session_response_try1 = await client.patch(f'{chunking_url}/{record_id}/sessions/{session_id}',
                                                     json={'state': 'abandon'},
                                                     headers=local_partition_header)
    assert abort_session_response_try1.status_code == 200

    abort_session_response_try2 = await client.patch(f'{chunking_url}/{record_id}/sessions/{session_id}',
                                                     json={'state': 'abandon'},
                                                     headers=local_partition_header)
    assert abort_session_response_try2.status_code == 409


@pytest.mark.parametrize("entity_type", EntityTypeParams)
@pytest.mark.anyio
async def test_valid_session_double_commit(test_app_without_consistency_client,
                                           local_partition_header,
                                           entity_type):
    """ Create session, append chunking with overlapped index, validate session """
    client = test_app_without_consistency_client
    record_id = await _create_record(client, entity_type, local_partition_header)
    chunking_url = Definitions[entity_type]['chunking_url']

    session_response = await client.post(f'{chunking_url}/{record_id}/sessions',
                                         json={'mode': 'update'},
                                         headers=local_partition_header)
    assert session_response.status_code == 200
    session_id = session_response.json()['id']

    chunk_1 = generate_df(['MD', 'X'], range(5, 10))
    await client.post(f'{chunking_url}/{record_id}/sessions/{session_id}/data',
                      content=chunk_1.to_json(orient='split'),
                      headers={'Content-Type': 'application/json', **local_partition_header})

    abort_session_response_try1 = await client.patch(f'{chunking_url}/{record_id}/sessions/{session_id}',
                                                     json={'state': 'commit'},
                                                     headers=local_partition_header)
    assert abort_session_response_try1.status_code == 200

    abort_session_response_try2 = await client.patch(f'{chunking_url}/{record_id}/sessions/{session_id}',
                                                     json={'state': 'commit'},
                                                     headers=local_partition_header)
    assert abort_session_response_try2.status_code == 409


@pytest.mark.parametrize("entity_type", EntityTypeParams)
@pytest.mark.anyio
async def test_session_unknown_record(test_app_without_consistency_client,
                                      local_partition_header,
                                      entity_type):
    """ Create session, append chunking with overlapped index, validate session """
    client = test_app_without_consistency_client
    chunking_url = Definitions[entity_type]['chunking_url']

    session_response = await client.post(f'{chunking_url}/123456/sessions',
                                         json={'mode': 'update'},
                                         headers=local_partition_header)

    assert session_response.status_code == 404


@pytest.mark.parametrize("entity_type", EntityTypeParams)
@pytest.mark.parametrize("enable_fast_track", enable_fast_track_params)
@pytest.mark.anyio
async def test_creates_two_sessions_one_record_with_chunks_different_format(test_app_without_consistency_client,
                                                                            local_partition_header,
                                                                            guard_enable_fast_track_config,
                                                                            entity_type, enable_fast_track):
    guard_enable_fast_track_config.enable_read_fast_track.value = enable_fast_track
    client = test_app_without_consistency_client
    record_id = await _create_record(client, entity_type, local_partition_header)
    chunking_url = Definitions[entity_type]['chunking_url']

    await _create_chunks(client, local_partition_header, entity_type, record_id=record_id, data_format='json', cols_ranges=[(['X'], range(5, 20))])
    await _create_chunks(client, local_partition_header, entity_type, record_id=record_id, data_format='parquet', cols_ranges=[(['Y'], range(5, 20)),
                                                                                                 (['Z'], range(5, 20))])
    data_response = await client.get(f'{chunking_url}/{record_id}/data', headers=local_partition_header)
    assert data_response.status_code == 200
    df = _create_df_from_response(data_response)
    assert df.shape == (15, 3)


@pytest.mark.parametrize("entity_type", EntityTypeParams)
@pytest.mark.parametrize("enable_fast_track", enable_fast_track_params)
@pytest.mark.anyio
async def test_creates_two_sessions_two_record_with_chunks(test_app_without_consistency_client,
                                                           local_partition_header,
                                                           guard_enable_fast_track_config,
                                                           entity_type, enable_fast_track):
    guard_enable_fast_track_config.enable_read_fast_track.value = enable_fast_track
    client = test_app_without_consistency_client
    record_id = await _create_record(client, entity_type, local_partition_header)
    another_record_id = await _create_record(client, entity_type, local_partition_header)
    chunking_url = Definitions[entity_type]['chunking_url']

    await _create_chunks(client, local_partition_header, entity_type, record_id=record_id, cols_ranges=[(['X'], range(5, 20))])
    await _create_chunks(client, local_partition_header, entity_type, record_id=another_record_id, cols_ranges=[(['Y'], range(0, 10)),
                                                                                  (['Z'], range(5, 10))])
    data_response = await client.get(f'{chunking_url}/{record_id}/data', headers=local_partition_header)
    assert data_response.status_code == 200
    df = _create_df_from_response(data_response)
    assert list(df.columns) == ['X']
    assert df.shape == (15, 1)

    another_data_response = await client.get(f'{chunking_url}/{another_record_id}/data', headers=local_partition_header)
    assert another_data_response.status_code == 200
    other_df = _create_df_from_response(another_data_response)
    assert sorted(other_df.columns) == ['Y', 'Z']
    assert other_df.shape == (10, 2)


@pytest.mark.parametrize("entity_type", EntityTypeParams)
@pytest.mark.anyio
async def test_session_sent_same_col_different_types(test_app_without_consistency_client,
                                                     local_partition_header,
                                                     entity_type):
    """ Create session, append chunking with overlapped index, validate session """
    client = test_app_without_consistency_client
    record_id = await _create_record(client, entity_type, local_partition_header)
    chunking_url = Definitions[entity_type]['chunking_url']

    session_response = await client.post(f'{chunking_url}/{record_id}/sessions',
                                         json={'mode': 'update'},
                                         headers=local_partition_header)
    assert session_response.status_code == 200
    session_id = session_response.json()['id']

    chunk_1 = generate_df(['MD', 'X'], range(10))
    chunk_response_1 = await client.post(f'{chunking_url}/{record_id}/sessions/{session_id}/data',
                                   content=chunk_1.to_json(orient='split'),
                                   headers={'Content-Type': 'application/json', **local_partition_header})
    assert chunk_response_1.status_code == 200

    chunk_2 = generate_df(['float_MD', 'str_X'], range(10, 20))
    chunk_2.rename(columns={'float_MD': 'MD', 'str_X': 'X'}, inplace=True)
    chunk_response_2 = await client.post(f'{chunking_url}/{record_id}/sessions/{session_id}/data',
                                   content=chunk_2.to_json(orient='split'),
                                   headers={'Content-Type': 'application/json', **local_partition_header})
    assert chunk_response_2.status_code == 200

    commit_response = await client.patch(f'{chunking_url}/{record_id}/sessions/{session_id}',
                                         json={'state': 'commit'},
                                         headers=local_partition_header)
    assert commit_response.status_code == 422


def _df_to_pyarrow_parquet(df_data: pd.DataFrame):
    """ Return a buffer containing parquet format file from the given dataframe """

    table = pa.Table.from_pandas(df=df_data)
    buf = pa.BufferOutputStream()
    pq.write_table(table, buf)
    return buf.getvalue().to_pybytes()


@pytest.mark.skip(reason="TODO: need to be fixed")
@pytest.mark.parametrize("entity_type", EntityTypeParams)
@pytest.mark.parametrize("columns_type", [
    [int(42), float(-42)],
    [int(42), float(-42), str('forty two')]
])
@pytest.mark.parametrize("content_type_header,create_func", [
    ('application/x-parquet', lambda df: _df_to_pyarrow_parquet(df)),
    ('application/json', lambda df: df.to_json(orient='split', date_format='iso')),
])
@pytest.mark.anyio
async def test_session_chunk_int(test_app_without_consistency_client,
                                 local_partition_header,
                                 entity_type, content_type_header, create_func,
                                 columns_type):
    client = test_app_without_consistency_client
    record_id = await _create_record(client, entity_type, local_partition_header)
    chunking_url = Definitions[entity_type]['chunking_url']

    rng = default_rng()
    json_data = {t: rng.random(10) for t in columns_type}
    df_data = pd.DataFrame(json_data)
    data_to_send = create_func(df_data)

    headers = {'content-type': content_type_header, **local_partition_header}
    expected_code = 422

    # there is a side effect with parquet format, if at least one col is str, then all cols are casted into str
    if content_type_header.endswith('parquet') and any((type(c) is str for c in columns_type)):
        expected_code = 200

    write_response = await client.post(f'{chunking_url}/{record_id}/data', content=data_to_send, headers=headers)
    assert write_response.status_code == expected_code

    session_response = await client.post(f'{chunking_url}/{record_id}/sessions',
                                         json={'mode': 'update'},
                                         headers=local_partition_header)
    assert session_response.status_code == 200
    session_id = session_response.json()['id']

    chunk_response_1 = await client.post(f'{chunking_url}/{record_id}/sessions/{session_id}/data',
                                   content=data_to_send,
                                   headers=headers)
    assert chunk_response_1.status_code == expected_code


@pytest.mark.parametrize("data_format", ['parquet', 'json'])
@pytest.mark.parametrize("accept_content", ['application/x-parquet', 'application/json'])
@pytest.mark.parametrize("columns_name", [
    list(map(str, range(100))),
    list(map(lambda x: f'test_{x}', range(100))),
    list(map(lambda x: f'{x}_test_{x % 10}', range(100)))
])
@pytest.mark.anyio
async def test_nat_sort_columns(test_app_without_consistency_client,
                                local_partition_header,
                                data_format, accept_content, columns_name):
    """ Create session, append chunking with consecutive index, validate session """

    entity_type = 'WellLog'
    client = test_app_without_consistency_client
    record_id = await _create_record(client, entity_type, local_partition_header)
    chunking_url = Definitions[entity_type]['chunking_url']

    # split in two chunks
    await _create_chunks(client, local_partition_header, entity_type, record_id=record_id, data_format=data_format,
                   cols_ranges=[(columns_name[:10], range(20)), (columns_name[10:], range(20))])

    data_response = await client.get(f'{chunking_url}/{record_id}/data',
                                     headers={'accept': accept_content, **local_partition_header})
    assert data_response.status_code == 200
    response_df = _create_df_from_response(data_response)
    assert set(response_df.columns) == set(columns_name)


@pytest.mark.parametrize("entity_type", ['WellLog'])
@pytest.mark.anyio
async def test_session_update_previous_version(test_app_without_consistency_client,
                                               local_partition_header,
                                               entity_type):
    """ create a session update on a previous version """

    client = test_app_without_consistency_client
    record_id = await _create_record(client, entity_type, local_partition_header)
    chunking_url = Definitions[entity_type]['chunking_url']
    base_url = Definitions[entity_type]['base_url']
    headers = {'Content-Type': 'application/x-parquet', **local_partition_header}
    nb_rows = 5
    version_data = [
        generate_df(['MD', 'X', 'Y'], range(nb_rows)),
        generate_df(['MD', 'X', 'Z'], range(nb_rows)),
        generate_df(['MD', 'A', 'B'], range(nb_rows))
    ]

    # create the different version of data
    for data in version_data:
        write_response = await client.post(f'{chunking_url}/{record_id}/data',
                                     content=data.to_parquet(engine="pyarrow"),
                                     headers=headers)
        assert write_response.status_code == 200

    versions_response = await client.get(f'{base_url}/{record_id}/versions', headers=local_partition_header)
    assert versions_response.status_code == 200
    versions = versions_response.json()['versions']
    versions_with_data = zip(versions[1:], version_data)
    assert len(versions) == len(version_data) + 1

    # update specific versions
    for from_version, data in versions_with_data:
        session_response = await client.post(f'{chunking_url}/{record_id}/sessions',
                                             json={"fromVersion": from_version, 'mode': 'update'},
                                             headers=local_partition_header)
        assert session_response.status_code == 200
        session_id = session_response.json()['id']

        new_curve = generate_df(['New'], range(nb_rows))
        chunk_response = await client.post(f'{chunking_url}/{record_id}/sessions/{session_id}/data',
                                     content=new_curve.to_parquet(engine="pyarrow"),
                                     headers=headers)
        assert chunk_response.status_code == 200

        commit_response = await client.patch(f'{chunking_url}/{record_id}/sessions/{session_id}',
                                             json={'state': 'commit'},
                                             headers=local_partition_header)
        assert commit_response.status_code == 200

        # check result
        get_response = await client.get(f'{chunking_url}/{record_id}/data', headers=local_partition_header)
        assert get_response.status_code == 200
        res_df = _create_df_from_response(get_response)
        expected_df = data
        expected_df['New'] = new_curve['New']
        expected_df = expected_df[sorted(expected_df.columns)]
        pd.testing.assert_frame_equal(expected_df, res_df, check_like=True)


@pytest.mark.parametrize("entity_type", ['WellLog'])
@pytest.mark.anyio
async def test_parquet_maintain_float_type(test_app_without_consistency_client,
                                           local_partition_header,
                                           entity_type):
    """ send float32 and float64 columns and check if the type is maintain """

    client = test_app_without_consistency_client
    record_id = await _create_record(client, entity_type, local_partition_header)
    chunking_url = Definitions[entity_type]['chunking_url']

    df = generate_df(['MD', 'float_32', 'float_64'], range(5))
    df = df.astype({'float_32': 'float32', 'float_64': 'float64'})

    # Without session
    write_response = await client.post(f'{chunking_url}/{record_id}/data',
                                 content=df.to_parquet(engine="pyarrow"),
                                 headers={'Content-Type': 'application/x-parquet', **local_partition_header})
    assert write_response.status_code == 200
    get_response = await client.get(f'{chunking_url}/{record_id}/data', headers=local_partition_header)
    assert get_response.status_code == 200
    res_df = _create_df_from_response(get_response)
    pd.testing.assert_frame_equal(df, res_df)

    # With session
    session_response = await client.post(f'{chunking_url}/{record_id}/sessions',
                                         json={'mode': 'update'},
                                         headers=local_partition_header)
    assert session_response.status_code == 200
    session_id = session_response.json()['id']

    new_chunk = generate_df(['MD', 'float_32', 'float_64'], range(5, 10))
    new_chunk = new_chunk.astype({'float_32': 'float32', 'float_64': 'float64'})

    chunk_response = await client.post(f'{chunking_url}/{record_id}/sessions/{session_id}/data',
                                 content=new_chunk.to_parquet(engine="pyarrow"),
                                 headers={'Content-Type': 'application/x-parquet', **local_partition_header})
    assert chunk_response.status_code == 200
    commit_response = await client.patch(f'{chunking_url}/{record_id}/sessions/{session_id}',
                                         json={'state': 'commit'},
                                         headers=local_partition_header)
    assert commit_response.status_code == 200

    df = pd.concat([df, new_chunk])

    get_response = await client.get(f'{chunking_url}/{record_id}/data', headers=local_partition_header)
    assert get_response.status_code == 200
    res_df = _create_df_from_response(get_response)
    pd.testing.assert_frame_equal(df, res_df)

    # with curve selection
    for curve in ('float_32', 'float_64'):
        get_response = await client.get(f'{chunking_url}/{record_id}/data',
                                        params={'curves': curve},
                                        headers=local_partition_header)
        assert get_response.status_code == 200
        res_df = _create_df_from_response(get_response)
        pd.testing.assert_frame_equal(df[[curve]], res_df)


@pytest.mark.parametrize("entity_type", EntityTypeParams)
@pytest.mark.anyio
async def test_send_json_parquet_in_one_session(test_app_without_consistency_client,
                                                local_partition_header,
                                                entity_type):
    """ send data in json format first and then in parquet format in one session,
        check if the session can be committed successfully """

    client = test_app_without_consistency_client
    record_id = await _create_record(client, entity_type, local_partition_header)

    # Create a session
    chunking_url = Definitions[entity_type]['chunking_url']
    create_session_response = await client.post(f'{chunking_url}/{record_id}/sessions',
                                                json={'mode': 'overwrite'},
                                                headers=local_partition_header)
    assert create_session_response.status_code == 200
    session_data = create_session_response.json()
    session_id = session_data['id']

    # append first chunk - JSON
    chunk_1 = generate_df(['COLUMN_MD', 'COLUMN_X'], range(5, 10))
    response_chunk_1 = await client.post(f'{chunking_url}/{record_id}/sessions/{session_id}/data',
                                         json=chunk_1.to_dict(orient='split'),
                                         headers=local_partition_header)

    assert response_chunk_1.status_code == 200

    # append first chunk - PARQUET
    chunk_2 = generate_df(['COLUMN_MD', 'COLUMN_X'], range(15, 20))
    headers = {'content-type': 'application/x-parquet', **local_partition_header}
    response_chunk_2 = await client.post(f'{chunking_url}/{record_id}/sessions/{session_id}/data',
                                   content=chunk_2.to_parquet(engine="pyarrow"), headers=headers)
    assert response_chunk_2.status_code == 200

    # COMMIT session
    commit_session_response = await client.patch(f'{chunking_url}/{record_id}/sessions/{session_id}',
                                                 json={'state': 'commit'},
                                                 headers=local_partition_header)

    assert commit_session_response.status_code == 200

    get_response = await client.get(f'{chunking_url}/{record_id}/data', headers=local_partition_header)
    assert get_response.status_code == 200


@pytest.mark.parametrize("entity_type", EntityTypeParams)
@pytest.mark.anyio
async def test_send_parquet_json_in_one_session(test_app_without_consistency_client,
                                                local_partition_header,
                                                entity_type):
    """ send data in parquet format first and then in json format in one session,
    check if the session can be committed successfully  """

    client = test_app_without_consistency_client
    record_id = await _create_record(client, entity_type, local_partition_header)

    # Create a session
    chunking_url = Definitions[entity_type]['chunking_url']
    create_session_response = await client.post(f'{chunking_url}/{record_id}/sessions',
                                                json={'mode': 'overwrite'},
                                                headers=local_partition_header)
    assert create_session_response.status_code == 200
    session_data = create_session_response.json()
    session_id = session_data['id']

    # append first chunk - PARQUET
    chunk_1 = generate_df(['COLUMN_MD', 'COLUMN_X'], range(15, 20))
    headers = {'content-type': 'application/x-parquet', **local_partition_header}

    response_chunk_1 = await client.post(f'{chunking_url}/{record_id}/sessions/{session_id}/data',
                                   content=chunk_1.to_parquet(engine="pyarrow"), headers=headers)
    assert response_chunk_1.status_code == 200

    # append first chunk - JSON
    chunk_2 = generate_df(['COLUMN_MD', 'COLUMN_X'], range(5, 10))
    response_chunk_2 = await client.post(f'{chunking_url}/{record_id}/sessions/{session_id}/data',
                                         json=chunk_2.to_dict(orient='split'),
                                         headers=local_partition_header)

    assert response_chunk_2.status_code == 200

    # COMMIT session
    commit_session_response = await client.patch(f'{chunking_url}/{record_id}/sessions/{session_id}',
                                                 json={'state': 'commit'},
                                                 headers=local_partition_header)

    assert commit_session_response.status_code == 200

    get_response = await client.get(f'{chunking_url}/{record_id}/data', headers=local_partition_header)
    assert get_response.status_code == 200


@pytest.mark.parametrize("entity_type", EntityTypeParams)
@pytest.mark.anyio
async def test_send_parquet_json_with_two_session(test_app_without_consistency_client,
                                                  local_partition_header,
                                                  entity_type):
    """ send parquet and json separately with two session, check if each session can be committed successfully"""
    client = test_app_without_consistency_client
    record_id = await _create_record(client, entity_type, local_partition_header)
    # append chunk - JSON
    await _create_chunks(client=client,
                         header=local_partition_header,
                   entity_type=entity_type,
                   cols_ranges=[
                       (['COLUMN_MD', 'COLUMN_X'], range(5, 10)),
                       (['COLUMN_MD', 'COLUMN_X'], range(15, 20))],
                   record_id=record_id,
                   session_mode='overwrite',
                   data_format='json')

    # append chunk - PARQUET
    await _create_chunks(client=client,
                         header=local_partition_header,
                   entity_type=entity_type,
                   cols_ranges=[
                       (['COLUMN_MD', 'COLUMN_X'], range(5, 10))],
                   record_id=record_id,
                   session_mode='update',
                   data_format='parquet')


@pytest.fixture()
def dataframe_for_filters():
    dic = {
        "A": range(20),
        "B": np.arange(20.0),
        "C": [str(i) for i in range(20)],
        "D": [i % 2 == 0 for i in range(20)]
    }
    df = pd.DataFrame(dic, index=range(20))
    return df


@pytest.mark.parametrize("entity_type", ['WellLog'])
@pytest.mark.parametrize("params, expected", [
    (["A:lt:5"], lambda df: df.loc[df["A"] < 5]),
    (["A:lte:5"], lambda df: df.loc[df["A"] <= 5]),
    (["A:eq:5"], lambda df: df.loc[df["A"] == 5]),
    (["A:neq:5"], lambda df: df.loc[df["A"] != 5]),
    (["A:gt:5"], lambda df: df.loc[df["A"] > 5]),
    (["A:gte:5"], lambda df: df.loc[df["A"] >= 5]),
    (["A:in:5,6,7"], lambda df: df.loc[df["A"].isin([5, 6, 7])]),
    (["B:lt:5.0"], lambda df: df.loc[df["B"] < 5.0]),
    (["B:lte:5.0"], lambda df: df.loc[df["B"] <= 5.0]),
    (["B:eq:5.0"], lambda df: df.loc[df["B"] == 5.0]),
    (["B:neq:5.0"], lambda df: df.loc[df["B"] != 5.0]),
    (["B:gt:5.0"], lambda df: df.loc[df["B"] > 5.0]),
    (["B:gte:5.0"], lambda df: df.loc[df["B"] >= 5.0]),
    (["B:in:5.0,6.0,7.0"], lambda df: df.loc[df["B"].isin([5.0, 6.0, 7.0])]),
    (["C:gt:'5'"], lambda df: df.loc[df["C"] > "5"]),
    (["C:gte:'5'"], lambda df: df.loc[df["C"] >= "5"]),
    (["C:gte:5s+++"], lambda df: df.loc[df["C"] >= "5s+++"]),
    (["C:eq:sss"], lambda df: df.loc[df["C"] == "sss"]),
    (["C:lt:'5'"], lambda df: df.loc[df["C"] < "5"]),
    (["C:lte:'5'"], lambda df: df.loc[df["C"] <= "5"]),
    (["C:eq:'5'"], lambda df: df.loc[df["C"] == "5"]),
    (["C:neq:'5'"], lambda df: df.loc[df["C"] != "5"]),
    (["C:in:'5','6','7'"], lambda df: df.loc[df["C"].isin(["5", "6", "7"])]),
    (["C:eq:abc:def"], lambda df: df.loc[df["C"] == "abc:def"]),
    (["D:eq:True"], lambda df: df.loc[df["D"] == True]),
    (["D:neq:True"], lambda df: df.loc[df["D"] != True]),
    (["D:eq:False"], lambda df: df.loc[df["D"] == False]),
    (["A:lt:5", "B:gte:5.0", "D:eq:True"], lambda df: df.loc[(df["A"] < 5) & (df["B"] >= 5.0) & (df["D"] == True)]),
    (["A:lt:5", "B:lte:5.0", "D:eq:True"], lambda df: df.loc[(df["A"] < 5) & (df["B"] <= 5.0) & (df["D"] == True)])
])
@pytest.mark.anyio
async def test_get_bulk_data_with_filters(test_app_without_consistency_client,
                                          local_partition_header,
                                          entity_type, params, expected,
                                          dataframe_for_filters):
    client = test_app_without_consistency_client
    record_id = await _create_record(client, entity_type, local_partition_header)
    headers = {'content-type': 'application/x-parquet', **local_partition_header}
    chunking_url = Definitions[entity_type]['chunking_url']
    response_send_data = await client.post(f'{chunking_url}/{record_id}/data',
                                     content=dataframe_for_filters.to_parquet(engine="pyarrow"), headers=headers)
    assert response_send_data.status_code == 200

    header_get_data = {'Accept': 'application/parquet', **local_partition_header}

    response_get_data = await client.get(f'{chunking_url}/{record_id}/data',
                                         headers=header_get_data,
                                         params={'filter': params})
    df = _create_df_from_response(response_get_data)

    expected_df = expected(dataframe_for_filters).copy()
    expected_df["C"] = expected_df["C"].astype("string")
    assert_frame_equal(df, expected(expected_df), check_dtype=False)


@pytest.mark.parametrize("entity_type", ['WellLog'])
@pytest.mark.parametrize("filter, limit, expected", [(["A:gt:5"], 5, lambda df: df.loc[df["A"] > 5]),
                                                     (["A:lt:5"], 5, lambda df: df.loc[df["A"] < 5]),
                                                     (["C:eq:'5'"], 5, lambda df: df.loc[df["A"] == 5]),
                                                     (["A:lt:5", "B:lte:5.0", "D:eq:True"], 5, lambda df: df.loc[
                                                         (df["A"] < 5) & (df["B"] <= 5.0) & (df["D"] == True)])])
@pytest.mark.anyio
async def test_get_bulk_data_with_filters_curves_offset(test_app_without_consistency_client,
                                                        local_partition_header,
                                                        entity_type, filter,
                                                        limit, expected, dataframe_for_filters):
    client = test_app_without_consistency_client
    record_id = await _create_record(client, entity_type, local_partition_header)
    headers = {'content-type': 'application/x-parquet', **local_partition_header}
    chunking_url = Definitions[entity_type]['chunking_url']
    response_send_data = await client.post(f'{chunking_url}/{record_id}/data',
                                     content=dataframe_for_filters.to_parquet(engine="pyarrow"), headers=headers)
    assert response_send_data.status_code == 200

    header_get_data = {'Accept': 'application/parquet', **local_partition_header}
    curve = ['A,B']
    for i in range(0, math.ceil(20 / limit)):
        response_get_data = await client.get(f'{chunking_url}/{record_id}/data', headers=header_get_data,
                                       params={'filter': filter, 'curves': curve, 'offset': i * limit, 'limit': limit})
        df = _create_df_from_response(response_get_data)
        df_expected = expected(dataframe_for_filters).iloc[i * limit:(i + 1) * limit][['A', 'B']]
        assert_frame_equal(df, df_expected)


@pytest.mark.parametrize("entity_type", ['WellLog'])
@pytest.mark.parametrize("filter, limit, curves, expected", [
    (["A:gt:5"], 5, ["A,B"], [5, 5, 4, 0]),
    (["A:lt:5"], 5, ["A,C"], [5, 0, 0, 0]),
    (["D:eq:True"], 5, ["C,D"], [5, 5, 0, 0]),
    (["C:in:'5','6','7'"], 5, ["B,D"], [3, 0, 0, 0]),

    # without filter
    ([], 7, ['B,D'], [7, 7, 6, 0]),
    ([], 7, [], [7, 7, 6, 0])
])
@pytest.mark.anyio
async def test_get_bulk_data_with_filters_curves_offset_describe(test_app_without_consistency_client,
                                                                 local_partition_header,
                                                                 dataframe_for_filters,
                                                                 entity_type,
                                                                 filter, limit, curves, expected):
    client = test_app_without_consistency_client
    record_id = await _create_record(client, entity_type, local_partition_header)
    headers = {'content-type': 'application/x-parquet', **local_partition_header}
    chunking_url = Definitions[entity_type]['chunking_url']
    response_send_data = await client.post(f'{chunking_url}/{record_id}/data',
                                     content=dataframe_for_filters.to_parquet(engine="pyarrow"), headers=headers)
    assert response_send_data.status_code == 200

    header_get_data = {'Accept': 'application/parquet', **local_partition_header}
    for i in range(0, math.ceil(20 / limit)):
        expected_columns = curves[0].split(',') if curves else list(dataframe_for_filters.columns)

        response_get_data = await client.get(f'{chunking_url}/{record_id}/data', headers=header_get_data,
                                       params={'filter': filter, 'curves': curves, 'offset': i * limit, 'limit': limit,
                                               'describe': True})
        assert response_get_data.json()['numberOfRows'] == expected[i]
        assert response_get_data.json()['columns'] == expected_columns


@pytest.mark.parametrize("entity_type", ['WellLog'])
@pytest.mark.parametrize("params, content, failure_status", [
    (['M:lt:5'], "Filtering error: Requested columns \'[\'M\']\' for filtering do not exist", 400),
    (['A:lt:5', 'A:lt:7'], "Filtering error: Same operator on the same column", 400),
    (['A:xx:5'], 'Filtering error: Invalid filter expression', 400),
    (['A:lt'], 'Filtering error: Invalid filter expression', 400)
])
@pytest.mark.anyio
async def test_get_bulk_data_with_filters_fail(test_app_without_consistency_client,
                                               local_partition_header,
                                               entity_type, params, content,
                                               failure_status, dataframe_for_filters):
    client = test_app_without_consistency_client
    record_id = await _create_record(client, entity_type, local_partition_header)
    headers = {'content-type': 'application/x-parquet', **local_partition_header}
    chunking_url = Definitions[entity_type]['chunking_url']
    response_send_data = await client.post(f'{chunking_url}/{record_id}/data',
                                     content=dataframe_for_filters.to_parquet(engine="pyarrow"), headers=headers)
    assert response_send_data.status_code == 200

    header_get_data = {'Accept': 'application/parquet', **local_partition_header}

    response_get_data = await client.get(f'{chunking_url}/{record_id}/data', headers=header_get_data,
                                   params={'filter': params})

    if content:
        assert content in response_get_data.json()['detail']
    assert response_get_data.status_code == failure_status


# todo - concurrent sessions using fromVersion in Integrations tests

@pytest.mark.parametrize("entity_type", EntityTypeParams)
@pytest.mark.parametrize("reserved_columns_name", ['__index_level_0__', '__null_dask_index__'])
@pytest.mark.parametrize("use_custom_index", [True, False])
@pytest.mark.anyio
async def test_none_in_index_error(test_app_without_consistency_client,
                                   local_partition_header,
                                   entity_type, reserved_columns_name,
                                   use_custom_index):
    client = test_app_without_consistency_client
    record_id = await _create_record(client, entity_type, local_partition_header)
    chunking_url = Definitions[entity_type]['chunking_url']

    # A column named '__index_level_0__' is internally used by PyArrow to save the index.
    # Sending column named the same way as regular column causes problems to read them with Dask.
    df = generate_df(['float-COLUMN_MD', 'COLUMN_X', reserved_columns_name], range(50))

    if use_custom_index:
        df = df.set_index('float-COLUMN_MD')

    response_get_data = await client.post(f'{chunking_url}/{record_id}/data',
                                    content=df.to_parquet(engine="pyarrow"),
                                    headers={'content-type': 'application/parquet', **local_partition_header})
    assert response_get_data.status_code == 422


@pytest.mark.parametrize("entity_type", EntityTypeParams)
@pytest.mark.anyio
async def test_read_too_many_columns(test_app_without_consistency_client,
                                     local_partition_header,
                                     entity_type):
    client = test_app_without_consistency_client
    record_id = await _create_record(client, entity_type, local_partition_header)
    chunking_url = Definitions[entity_type]['chunking_url']

    response = await client.post(f'{chunking_url}/{record_id}/sessions',
                                 json={'mode': 'update'},
                                 headers=local_partition_header)
    assert response.status_code == 200
    session_id = response.json()['id']

    df = generate_df([f'var[{i}]' for i in range(int(WRITE_MAX_COLUMNS_COUNT/2) + 1)], range(5))
    response = await client.post(f'{chunking_url}/{record_id}/sessions/{session_id}/data',
                           content=df.to_parquet(engine="pyarrow"),
                           headers={'content-type': 'application/parquet', **local_partition_header})
    assert response.status_code == 200
    df = generate_df([f'var[{i}]' for i in range(int(WRITE_MAX_COLUMNS_COUNT/2) + 1, WRITE_MAX_COLUMNS_COUNT + 1)], range(5))
    response = await client.post(f'{chunking_url}/{record_id}/sessions/{session_id}/data',
                           content=df.to_parquet(engine="pyarrow"),
                           headers={'content-type': 'application/parquet', **local_partition_header})
    assert response.status_code == 200

    response = await client.patch(f'{chunking_url}/{record_id}/sessions/{session_id}',
                                  json={'state': 'commit'},
                                  headers=local_partition_header)
    assert response.status_code == 200

    get_describe_response = await client.get(f'{chunking_url}/{record_id}/data',
                                       headers={'Accept': 'application/parquet', **local_partition_header},
                                       params={'describe': True})
    assert get_describe_response.status_code == 200

    get_all_cols_response = await client.get(f'{chunking_url}/{record_id}/data',
                                       headers={'Accept': 'application/parquet', **local_partition_header},)
    assert get_all_cols_response.status_code == 413
    details = get_all_cols_response.json().get('detail', str())
    assert "Too many columns" in details

    get_response = await client.get(f'{chunking_url}/{record_id}/data',
                              headers={'Accept': 'application/parquet', **local_partition_header},
                              params={'curves': f'var[0:{READ_MAX_COLUMNS_COUNT - 1}]'})
    assert get_response.status_code == 200

    get_response = await client.get(f'{chunking_url}/{record_id}/data',
                              headers={'Accept': 'application/parquet', **local_partition_header},
                              params={'curves': f'var[0:{READ_MAX_COLUMNS_COUNT + 1}]'})
    assert get_response.status_code == 404
    assert "Bulk error" in get_response.json().get('detail', str())


@pytest.mark.parametrize("entity_type", EntityTypeParams)
@pytest.mark.anyio
async def test_many_columns_ensure_effective_cols_count_matter(test_app_without_consistency_client,
                                                               local_partition_header,
                                                               entity_type):
    client = test_app_without_consistency_client
    record_id = await _create_record(client, entity_type, local_partition_header)
    chunking_url = Definitions[entity_type]['chunking_url']

    effective_cols_count = 50
    df = generate_df([f'var[{i}]' for i in range(effective_cols_count)], range(2))
    write_response = await client.post(f'{chunking_url}/{record_id}/data',
                                 content=df.to_parquet(engine="pyarrow"),
                                 headers={'content-type': 'application/parquet', **local_partition_header})
    assert write_response.status_code == 200

    get_response = await client.get(f'{chunking_url}/{record_id}/data',
                              headers={'Accept': 'application/parquet', **local_partition_header},
                              params={'curves': f'var[0:{READ_MAX_COLUMNS_COUNT + 10}]'})
    assert get_response.status_code == 404, \
        "Ensure only existing columns are taken into account for max cols limit"


@pytest.mark.parametrize("entity_type", EntityTypeParams)
@pytest.mark.anyio
async def test_write_too_many_columns(test_app_without_consistency_client,
                                      local_partition_header,
                                      entity_type):
    client = test_app_without_consistency_client
    record_id = await _create_record(client, entity_type, local_partition_header)
    chunking_url = Definitions[entity_type]['chunking_url']

    df = generate_df([f'var[{i}]' for i in range(READ_MAX_COLUMNS_COUNT + 1)], range(2))
    response = await client.post(f'{chunking_url}/{record_id}/data',
                           content=df.to_parquet(engine="pyarrow"),
                           headers={'content-type': 'application/parquet', **local_partition_header})
    assert response.status_code == 413
    assert 'Too many columns' in response.text


@pytest.mark.parametrize("entity_type", EntityTypeParams)
@pytest.mark.anyio
async def test_write_too_many_columns_session(test_app_without_consistency_client,
                                              local_partition_header,
                                              entity_type):
    """ send parquet and json separately with two session, check if each session can be committed successfully"""
    client = test_app_without_consistency_client
    record_id = await _create_record(client, entity_type, local_partition_header)

    chunking_url = Definitions[entity_type]["chunking_url"]
    session_response = await client.post(f'{chunking_url}/{record_id}/sessions',
                                         json={'mode': 'overwrite'},
                                         headers=local_partition_header)
    session_id = session_response.json()['id']

    df = generate_df([f'var[{i}]' for i in range(WRITE_MAX_COLUMNS_COUNT + 1)], range(2))
    response = await client.post(f'{chunking_url}/{record_id}/sessions/{session_id}/data',
                           content=df.to_parquet(engine="pyarrow"),
                           headers={'content-type': 'application/parquet', **local_partition_header})
    assert response.status_code == 413
    assert 'Too many columns' in response.text

def assert_mock_chunk(tracing_mock, chunk_df):
    tracing_mock.assert_called_with({"df rows count": chunk_df.shape[0], "df columns count": chunk_df.shape[1],
                                     'df index start': str(chunk_df.index[0]), 'df index end': str(chunk_df.index[-1]),
                                     'df index type': str(chunk_df.index.dtype)
                                     }, TracingMode.CURRENT_SPAN)


@pytest.mark.skip(reason="Tests with Dask are skipped.")
@pytest.mark.parametrize("entity_type", EntityTypeParams)
@pytest.mark.anyio
async def test_bulk_tracing(test_app_without_consistency_client,
                            local_partition_header,
                            entity_type):
    client = test_app_without_consistency_client
    record_id = await _create_record(client, entity_type, local_partition_header)
    chunking_url = Definitions[entity_type]['chunking_url']

    with mock.patch('app.bulk_persistence.dask.traces._add_trace_attributes') as mock_mock:
        session_response = await client.post(f'{chunking_url}/{record_id}/sessions',
                                             json={'mode': 'update'},
                                             headers=local_partition_header)
        assert session_response.status_code == 200
        session_id = session_response.json()['id']
        send_chunk_url = f'{chunking_url}/{record_id}/sessions/{session_id}/data'

        chunk_1 = generate_df(['MD', 'X'], range(0, 5))
        await _send_chunk(client, local_partition_header, send_chunk_url, chunk_1, 'parquet')
        assert_mock_chunk(mock_mock, chunk_1)

        chunk_2 = generate_df(['MD', 'X'], range(10, 30))
        await _send_chunk(client, local_partition_header, send_chunk_url, chunk_2, 'parquet')
        assert_mock_chunk(mock_mock, chunk_2)

        chunk_3 = generate_df(['Y', 'Z'], range(10, 30))
        await _send_chunk(client, local_partition_header, send_chunk_url, chunk_3, 'parquet')
        assert_mock_chunk(mock_mock, chunk_3)

        commit_response = await client.patch(f'{chunking_url}/{record_id}/sessions/{session_id}',
                                             json={'state': 'commit'},
                                             headers=local_partition_header)
        assert commit_response.status_code == 200

        mock_mock.assert_any_call({'session-mode': SessionUpdateMode.Update}, TracingMode.ROOT_SPAN)
        mock_mock.assert_any_call({'chunks-count': 3}, TracingMode.ROOT_SPAN)
        mock_mock.assert_any_call({'chunks-distinct-index': 2}, TracingMode.ROOT_SPAN)
        mock_mock.assert_any_call({'catalog-row-count': 25, 'catalog-col-count': 4}, TracingMode.ROOT_SPAN)

        data_response = await client.get(f'{chunking_url}/{record_id}/data',
                                         headers={'content-type': 'application/parquet', **local_partition_header})
        assert data_response.status_code == 200
        retrieved_df = _create_df_from_response(data_response)
        assert_mock_chunk(mock_mock, retrieved_df)

        data_df = generate_df(['A', 'B', 'C'], range(0, 30))
        write_response = await client.post(f'{chunking_url}/{record_id}/data', content=_df_to_format(data_df, 'parquet'),
                                     headers={'content-type': 'application/parquet', **local_partition_header})
        assert write_response.status_code == 200
        assert_mock_chunk(mock_mock, data_df)


@pytest.mark.parametrize("entity_type", [
    'WellLog',
    'WellboreTrajectory'
])
@pytest.mark.parametrize("add_session_meta_attribute", [
    True,
    False
])
@pytest.mark.parametrize("extendedLoadCompleted_value", [
    "",
    "True",
    "true",
    "False",
    "something-else",
    True, 11 # Typing validation
])
@pytest.mark.anyio
async def test_session_meta_extended_load_completed(test_app_without_consistency_client,
                                                    local_partition_header,
                                                    entity_type,
                                                    add_session_meta_attribute, extendedLoadCompleted_value):
    """ Create session, append chunking with consecutive index, validate session """

    async def _check_record(expected_is_extended_load):
        _record_response = await client.get(f'{base_url}/{record_id}', headers=local_partition_header)

        assert _record_response.status_code == 200
        if add_session_meta_attribute:
            assert _record_response.json().get("data", {}).get("IsExtendedLoad", None) is expected_is_extended_load
        else:
            assert "IsExtendedLoad" not in _record_response.json().get("data", {}), \
                "'IsExtendedLoad' should be added if record has not the field data.IsExtendedLoad set as True"

    client = test_app_without_consistency_client
    chunking_url = Definitions[entity_type]['chunking_url']
    base_url = Definitions[entity_type]['base_url']
    data_format = "parquet"
    session_meta_dict = {
        "meta": {"extendedLoadCompleted": extendedLoadCompleted_value}
    }

    # field data.IsExtendedLoad exists only for WellLog and WellboreTrajectory
    record_id = await _create_record(client, entity_type, local_partition_header, is_extended_load=add_session_meta_attribute)

    # before commit the attribute 'IsExtendedLoad' is set to True
    await _check_record(expected_is_extended_load=True)

    await _create_chunks(client, local_partition_header, entity_type, record_id=record_id, data_format=data_format,
                         json_kwargs=session_meta_dict, cols_ranges=[(['X'], range(10))])

    if str(extendedLoadCompleted_value).lower() == "true":
        # after commit the attribute 'IsExtendedLoad' is set to False
        await _check_record(expected_is_extended_load=False)
    else:
        # attribute 'IsExtendedLoad' is not changed if is_extended_load_value is correct
        await _check_record(expected_is_extended_load=True)

    bulk_data_response = await client.get(f'{chunking_url}/{record_id}/data', headers=local_partition_header)
    assert bulk_data_response.status_code == 200
