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

"""
This test ensures the API spec committed with the sources stays accurate.
If the test fails, it replaces the saved spec with the current version.
The updated spec file must then be committed with the latest changes.
"""

import pytest
import rapidjson as json
from openapi_spec_validator import validate

from app.conf import Config

OPENAPI_PATH = 'docs/api/community/v1/openapi.json'


@pytest.fixture
async def openapi_json(app_configurable_with_testclient):
    app, _ = app_configurable_with_testclient()

    # FastAPI adds root_path to servers on the first HTTP request, not app.openapi().
    openapi_spec = {**app.openapi(), "servers": [{"url": Config.openapi_prefix.value}]}
    yield openapi_spec


@pytest.mark.anyio
async def test_api_spec(openapi_json):
    openapi_text = json.dumps(openapi_json, sort_keys=True, indent=2)
    # get the saved spec
    with open(OPENAPI_PATH, 'r') as specfile:
        specfile_json = json.load(specfile)
        specfile_text = json.dumps(specfile_json, sort_keys=True, indent=2)
    # compare formatted json strings
    if openapi_text != specfile_text:
        # save updated spec
        with open(OPENAPI_PATH, 'w') as specfile:
            specfile.write(openapi_text)
        # assert error
        assert False, f"{OPENAPI_PATH} has changed, commit the updated file"


@pytest.mark.anyio
async def test_served_api_spec_matches_baseline(openapi_json, app_configurable_with_testclient):
    _, client = app_configurable_with_testclient()
    response = await client.get(f"{Config.openapi_prefix.value}/openapi.json")

    assert response.status_code == 200
    assert response.json() == openapi_json


@pytest.mark.anyio
async def test_api_spec_for_duplicates(openapi_json):
    # Check operationId for all paths are different
    # structure is
    # root
    #   + paths
    #       + url for instance "/alpha/ddms/v3/welllogs/{record_id}/data"
    #           + method for instance get, post, ...
    #               + operationId
    path_dict = openapi_json.get("paths", None)
    operation_id_set = set()
    assert path_dict is not None
    for url, url_dict in path_dict.items():
        for method, method_dict in url_dict.items():
            operation_id = method_dict.get("operationId", None)
            assert operation_id not in operation_id_set, f"{method}:{url} {operation_id} already defined"
            operation_id_set.add(operation_id)


@pytest.mark.anyio
async def test_open_api_validity(openapi_json):
    validate(openapi_json)


@pytest.mark.anyio
@pytest.mark.parametrize("entity", ["ppfgdataset", "wellboretrajectories", "welllogs", "wellpressuretestrawmeasurement"])
@pytest.mark.parametrize(("method", "suffix"), [("post", ""), ("patch", "/{session_id}")])
async def test_named_session_examples_are_media_type_examples(openapi_json, entity, method, suffix):
    path = f"/ddms/v3/{entity}/{{record_id}}/sessions{suffix}"
    media_type = openapi_json["paths"][path][method]["requestBody"]["content"]["application/json"]

    assert isinstance(media_type.get("examples"), dict)
    assert media_type["examples"]
    assert not isinstance(media_type["schema"].get("examples"), dict)
