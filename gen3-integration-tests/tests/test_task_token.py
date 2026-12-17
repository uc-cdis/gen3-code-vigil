"""
See Fence task token docs:
https://github.com/uc-cdis/fence/blob/master/docs/additional_documentation/task_tokens.md

The task token integration with Gen3Workflow/TES is included in `tests/test_gen3_workflow.py`.
"""

import json
import re
import time

import jwt
import pytest
import requests
import utils.gen3_admin_tasks as gat
from services.fence import Fence
from services.gen3workflow import (
    S3_FOLDER_NAME,
    VALID_USER,
    Gen3Workflow,
    WorkflowStorageConfig,
    _print_tes_apps_logs,
    base_tes_payload,
    get_executor_log,
)

# Token lifetimes as configured in Fence in the CI environment. `DEFAULT_TASK_TOKEN_TTL` is not
# configured for any type, so the default falls back to MAX_ACCESS_TOKEN_TTL (set to 3600).
DEFAULT_TASK_TOKEN_TTL = 3600
MAX_WORKFLOW_TASK_TOKEN_TTL = 4000

# `main`, `user0` and `dummy-one` have blanket access to any WORKFLOW task token lifetime.
# `user1` has access to 3600 (the default) and 3777, and `user2` to 3777 only.
LONGER_WORKFLOW_TASK_TOKEN_TTL = 3777

# allow extra time for the proxy startup, the nonce challenge/retry round trip, the
# arborist call, etc
PROXY_GRACE_PERIOD_SEC = 30


@pytest.mark.skipif(
    "fence" not in pytest.deployed_services,
    reason="fence service is not running on this environment",
)
@pytest.mark.skipif(
    gat.service_version_lower_than("fence", "2026.11", "15.0.0"),
    reason="Current fence version doesn't have the changes for this test",
)
@pytest.mark.fence
class TestTaskToken(object):
    @classmethod
    def setup_class(cls):
        cls.fence = Fence()

    def test_obtain_task_token_failure_without_proxy(self):
        """
        Test that task tokens are only given to users with access, and only for valid DPoP requests.
        """
        url = f"{pytest.root_url}/user/credentials/api/access_token?task_token=WORKFLOW"
        res = requests.post(
            url, json={"api_key": pytest.api_keys["main_account"]["api_key"]}
        )
        assert res.status_code == 400, res.text
        assert "Invalid DPoP request" in res.text

    def test_obtain_task_token_success(self):
        """
        Should be able to obtain a task token by going through the DPoP proxy.

        MAX_ACCESS_TOKEN_TTL is 3600 and MAX_TASK_TOKEN_TTL.WORKFLOW is 4000. A user with
        blanket access to any WORKFLOW task token TTL can request a WORKFLOW task token
        with a lifetime > 3600 and <= 4000.
        """
        requested_exp = LONGER_WORKFLOW_TASK_TOKEN_TTL
        with self.fence.get_dpop_bound_task_token(
            "WORKFLOW", expires_in=requested_exp
        ) as (
            workflow_task_token,
            _,
        ):
            exp = jwt.decode(
                workflow_task_token,
                algorithms=["RS256"],
                options={"verify_signature": False},
            )["exp"]
        now = int(time.time())
        assert requested_exp - PROXY_GRACE_PERIOD_SEC <= exp - now <= requested_exp

    @pytest.mark.skipif(
        # minimum Fence versions with the updated `DEFAULT_TASK_TOKEN_TTL` and
        # `MAX_TASK_TOKEN_TTL` logic
        gat.service_version_lower_than("fence", "2027.01", "16.2.0"),
        reason="Current fence version doesn't have the changes for this test",
    )
    @pytest.mark.parametrize(
        ["user", "expires_in", "expected_status_code"],
        [
            # blanket access (/services/fence/task-token/WORKFLOW): can omit `expires_in`
            # to get the default, and can request any lifetime up to the max
            ("main_account", None, 200),
            ("main_account", LONGER_WORKFLOW_TASK_TOKEN_TTL, 200),
            ("main_account", MAX_WORKFLOW_TASK_TOKEN_TTL, 200),
            # above the max: error, even with blanket access
            ("main_account", MAX_WORKFLOW_TASK_TOKEN_TTL + 1, 400),
            # access to the default lifetime (/services/fence/task-token/WORKFLOW/3600)
            # and to a longer one (/services/fence/task-token/WORKFLOW/3777): can omit
            # `expires_in` to get the default
            ("user1_account", None, 200),
            ("user1_account", DEFAULT_TASK_TOKEN_TTL, 200),
            ("user1_account", LONGER_WORKFLOW_TASK_TOKEN_TTL, 200),
            # no access to a lifetime in between 3600 and 3777
            ("user1_account", DEFAULT_TASK_TOKEN_TTL + 1, 403),
            # no access to a lifetime above 3777
            ("user1_account", LONGER_WORKFLOW_TASK_TOKEN_TTL + 1, 403),
            # access to a longer lifetime only (/services/fence/task-token/WORKFLOW/3777):
            # must explicitly request that lifetime, cannot omit `expires_in` to get the
            # default
            ("user2_account", LONGER_WORKFLOW_TASK_TOKEN_TTL, 200),
            ("user2_account", None, 403),
            ("user2_account", DEFAULT_TASK_TOKEN_TTL, 403),
            ("user2_account", LONGER_WORKFLOW_TASK_TOKEN_TTL + 1, 403),
        ],
    )
    def test_task_token_ttl_access(self, user, expires_in, expected_status_code):
        """
        A user with blanket access to a task token type can request any lifetime up
        to the max, and gets the default lifetime when omitting `expires_in`.
        A user with access to specific lifetimes (e.g. "/services/fence/task-token/WORKFLOW/3777")
        can only request exactly these lifetimes, and can only omit `expires_in` if they have access to the default lifetime.
        Nobody can request a lifetime above the max.
        """
        with self.fence.get_dpop_bound_task_token(
            "WORKFLOW",
            user=user,
            expires_in=expires_in,
            expected_status_code=expected_status_code,
        ) as (token, _):
            if expected_status_code != 200:
                assert token == None
                return
            exp = jwt.decode(
                token, algorithms=["RS256"], options={"verify_signature": False}
            )["exp"]
        now = int(time.time())
        expected_ttl = expires_in or DEFAULT_TASK_TOKEN_TTL
        assert expected_ttl - PROXY_GRACE_PERIOD_SEC <= exp - now <= expected_ttl

    def test_obtain_task_token_max_ttl(self):
        """
        A lifetime > MAX_ACCESS_TOKEN_TTL should not work for task token type != WORKFLOW since
        it's not configured in MAX_TASK_TOKEN_TTL.
        """
        requested_exp = DEFAULT_TASK_TOKEN_TTL + 177
        if not gat.service_version_lower_than("fence", "2026.12", "15.2.0"):
            with self.fence.get_dpop_bound_task_token(
                "FOO", expires_in=requested_exp, expected_status_code=400
            ) as (
                token,
                url,
            ):
                assert token == None
                assert url == None
        else:
            # TODO: remove this block once fence is updated everywhere
            with self.fence.get_dpop_bound_task_token(
                "FOO", expires_in=requested_exp
            ) as (
                other_task_token,
                _,
            ):
                exp = jwt.decode(
                    other_task_token,
                    algorithms=["RS256"],
                    options={"verify_signature": False},
                )["exp"]
            now = int(time.time())
            assert (
                DEFAULT_TASK_TOKEN_TTL - PROXY_GRACE_PERIOD_SEC
                <= exp - now
                <= DEFAULT_TASK_TOKEN_TTL
            )

    def test_obtain_task_token_unsupported_type(self):
        """
        Requesting a task token with a non-allowed type (not configured in Fence's
        ALLOWED_TASK_TOKEN_TYPES) should not work.
        """
        with self.fence.get_dpop_bound_task_token("BAR", expected_status_code=400) as (
            token,
            url,
        ):
            assert token == None
            assert url == None

    def test_obtain_task_token_unauthorized(self):
        """
        A user without access to a task token type should not be able to obtain a token of that type
        """
        with self.fence.get_dpop_bound_task_token(
            "FOO", user="user2_account", expected_status_code=403
        ) as (token, url):
            assert token == None
            assert url == None

    @pytest.mark.skipif(
        gat.service_version_lower_than("arborist", "2026.12", "4.2.0"),
        reason="Current arborist version doesn't have the changes for this test",
    )
    @pytest.mark.parametrize(
        ["token_type", "expected_aud", "expected_status_code"],
        [
            ("regular", None, 200),
            ("regular", "gen3", 200),
            ("regular", "WORKFLOW", 401),
            ("WORKFLOW", None, 401),
            ("WORKFLOW", "gen3", 401),
            ("WORKFLOW", "WORKFLOW", 200),
            ("WORKFLOW", "FOO", 401),
        ],
    )
    def test_token_audience_against_arborist(
        self, token_type, expected_aud, expected_status_code
    ):
        """
        Token audience validation was added to Arborist as part of the task token feature.
        We test various scenarios to ensure the audience is validated as expected by the
        `GET /authz/mapping` endpoint (currently the only Arborist endpoint with token validation
        that is publicly exposed).
        """
        # obtain a regular token or a task token
        get_token_context = self.fence.get_token_and_gen3_url("main_account")
        if token_type != "regular":
            get_token_context = self.fence.get_dpop_bound_task_token(token_type)

        # use the token against an Arborist endpoint
        with get_token_context as (token, _):
            url = f"{pytest.root_url}/authz/mapping"
            if expected_aud:
                url += f"?aud={expected_aud}"
            res = requests.get(url, headers={"Authorization": f"bearer {token}"})
            assert res.status_code == expected_status_code, (
                res.text
                if expected_status_code == 200
                else f"Expected error {expected_status_code}"
            )


@pytest.mark.skipif(
    "funnel" not in pytest.deployed_services,
    reason="funnel service is not running on this environment",
)
@pytest.mark.skipif(
    "gen3-workflow" not in pytest.deployed_services,
    reason="gen3-workflow service is not running on this environment",
)
@pytest.mark.skipif(
    "localhost" in pytest.hostname,
    reason="DPoP is not supported by the Kind CI",
)
@pytest.mark.gen3_workflow
class TestTaskTokenWithGen3Workflow:
    """
    Using a separate class so we can apply the pytest marks above to all the tests that require
    gen3-workflow without repeating them for each test.
    """

    @classmethod
    def setup_class(cls):
        cls.fence = Fence()
        cls.gen3_workflow = Gen3Workflow()
        cls.s3_storage_config = WorkflowStorageConfig.from_dict(
            cls.gen3_workflow.setup_storage()
        )

    def get_unique_s3_prefix_per_test_case(self, request):
        """
        Return an S3 path prefix unique to the current test case, so that tests running in
        parallel don't read/write the same files.
        """
        test_case_name = re.sub(r"[^A-Za-z0-9_-]+", "_", request.node.name).strip("_")
        return f"{self.s3_storage_config.bucket_name}/{S3_FOLDER_NAME}/{test_case_name}"

    def test_dpop_task_token_endpoints_with_regular_token(self):
        """
        Use a regular token to hit an endpoint that requires DPoP-bound task tokens.
        """
        with self.fence.get_token_and_gen3_url("main_account") as (
            regular_token,
            _,
        ):
            # fail to use a regular (non-DPoP, non-task) token on a WORKFLOW endpoint that requires
            # DPoP
            url = f"{pytest.root_url}/ga4gh/tes/v1/tasks"
            res = requests.post(
                url, headers={"Authorization": f"bearer {regular_token}"}
            )
            assert res.status_code == 401, "Should not be allowed to create a TES task"
            assert res.json().get("error") == "dpop_required"

            # fail to use a regular (non-DPoP, non-task) token on a WORKFLOW endpoint that requires
            # DPoP, even when using the `dpop` keyword instead of the `bearer` keyword in the auth
            # header
            url = f"{pytest.root_url}/ga4gh/tes/v1/tasks"
            res = requests.post(url, headers={"Authorization": f"dpop {regular_token}"})
            assert res.status_code == 401, "Should not be allowed to create a TES task"
            assert res.json().get("error") == "dpop_required"

    def test_non_dpop_task_token_endpoints_with_regular_token(self):
        """
        Use a regular token to hit an endpoint that supports, but does not require, DPoP-bound task
        tokens.
        """
        with self.fence.get_token_and_gen3_url("main_account") as (
            regular_token,
            _,
        ):
            # using the `bearer` scheme: should succeed
            url = f"{pytest.root_url}/ga4gh/tes/v1/tasks"
            res = requests.get(
                url, headers={"Authorization": f"bearer {regular_token}"}
            )
            assert res.status_code == 200, "Should be allowed to list TES tasks"

            # using the `dpop` scheme without using a DPoP-bound token: should fail
            res = requests.get(url, headers={"Authorization": f"dpop {regular_token}"})
            assert res.status_code == 401, "Should not be allowed to list TES tasks"
            assert res.json().get("error") == "dpop_required"

    def test_call_task_token_endpoint_anonymously(self):
        """
        Anonymous calls fail on WORKFLOW endpoints that requires DPoP, and
        succeed on WORKFLOW endpoints that do NOT require DPoP
        """
        # DPoP required: anonymous call rejected
        url = f"{pytest.root_url}/ga4gh/tes/v1/tasks"
        res = requests.post(url)
        assert (
            res.status_code == 401
        ), "Anonynous user should not be allowed to create a TES task"
        assert res.json().get("error") == "dpop_required"

        # DPoP not required: anonymous call accepted
        res = requests.get(f"{url}?all")
        assert (
            res.status_code == 200
        ), "Anonynous user should be allowed to list TES tasks"

    def test_task_token_audience_mismatch(self):
        """
        Fail to use a WORKFLOW task token on non-WORKFLOW endpoints.
        Fail to use a non-WORKFLOW task token on a WORKFLOW endpoint.
        """
        with self.fence.get_dpop_bound_task_token("WORKFLOW") as (
            workflow_task_token,
            _,
        ):
            # should fail to hit a Fence endpoint with a WORKFLOW token
            url = f"{pytest.root_url}/user/user"
            res = requests.get(
                url, headers={"Authorization": f"bearer {workflow_task_token}"}
            )
            assert res.status_code == 401, res.text
            assert "token audience validation failed" in res.text

        # should fail to hit a WORKFLOW endpoint with a non-WORKFLOW token
        with self.fence.get_dpop_bound_task_token("FOO") as (
            foo_task_token,
            proxy_url,
        ):
            url = f"{proxy_url}/ga4gh/tes/v1/tasks"
            res = requests.get(
                url, headers={"Authorization": f"bearer {foo_task_token}"}
            )
            assert res.status_code == 401, "Should not be allowed to list TES tasks"
            assert (
                "The access token is missing, malformed, expired or not accepted here"
                in res.text
            )

    @pytest.mark.skipif(
        gat.service_version_lower_than("arborist", "2026.12", "4.2.0"),
        reason="Current arborist version doesn't have the changes for this test",
    )
    @pytest.mark.skipif(
        "indexd" not in pytest.deployed_services,
        reason="indexd service is not running on this environment",
    )
    def test_task_token_audience_mismatch_indexd(self):
        with self.fence.get_dpop_bound_task_token("WORKFLOW") as (
            workflow_task_token,
            _,
        ):
            # should fail to hit a non-Fence, non-WORKFLOW endpoint (indexd) with a WORKFLOW token
            data = {
                "form": "object",
                "size": 0,
                "urls": [],
                "hashes": {"md5": "f36c8c3a550320a66b780768320d14bb"},
            }
            res = requests.post(
                f"{pytest.root_url}/index/index",
                json=data,
                headers={"Authorization": f"bearer {workflow_task_token}"},
            )
            assert res.status_code == 401, res.text
            assert (
                "token missing required audience (at least one of: gen3); contains: WORKFLOW"
                in res.text
            )

    def test_task_token_success_when_required(self, request):
        """
        Succeed using a WORKFLOW task token on a WORKFLOW endpoint that requires DPoP
        """
        with self.fence.get_dpop_bound_task_token("WORKFLOW") as (
            workflow_task_token,
            proxy_url,
        ):
            res = requests.post(
                f"{proxy_url}/ga4gh/tes/v1/tasks",
                headers={"Authorization": f"bearer {workflow_task_token}"},
                json={
                    "name": request.node.name,
                    "executors": [
                        {
                            "image": "quay.io/cdis/alpine:3.24.3",
                            "command": ["echo done"],
                        }
                    ],
                },
            )
            assert res.status_code == 200, res.text
            task_id = res.json()["id"]

            # clean up: cancel the task we just created
            res = requests.post(
                url=f"{proxy_url}/ga4gh/tes/v1/tasks/{task_id}:cancel",
                headers={"Authorization": f"bearer {workflow_task_token}"},
            )
            assert res.status_code == 200, "Failed to cancel task"

    def test_task_token_success_when_not_required(self):
        """
        Succeed using a WORKFLOW task token on a WORKFLOW endpoint, even if it does not
        require DPoP
        """
        with self.fence.get_dpop_bound_task_token("WORKFLOW") as (
            workflow_task_token,
            proxy_url,
        ):
            res = requests.get(
                f"{proxy_url}/ga4gh/tes/v1/tasks",
                headers={"Authorization": f"bearer {workflow_task_token}"},
            )
            assert res.status_code == 200, res.text

    def test_task_token_denylist(self):
        """
        Test that task tokens can be revoked/denylisted, after which they should not be accepted by
        the server anymore.
        """
        with self.fence.get_dpop_bound_task_token("WORKFLOW") as (
            task_token,
            proxy_url,
        ):
            # check that the token can be used
            url = f"{proxy_url}/ga4gh/tes/v1/tasks"
            res = requests.get(url, headers={"Authorization": f"bearer {task_token}"})
            assert res.status_code == 200, res.text

            # denylist the token
            self.fence.revoke_token(task_token)

            # the server should now reject the token
            url = f"{proxy_url}/ga4gh/tes/v1/tasks"
            res = requests.get(url, headers={"Authorization": f"bearer {task_token}"})
            assert res.status_code == 403, "Should not be allowed to list TES tasks"

    @pytest.mark.skipif(
        gat.service_version_lower_than("fence", "2026.11", "15.0.0"),
        reason="Current fence version doesn't have the changes for this test",
    )
    @pytest.mark.skipif(
        "localhost" in pytest.hostname,
        reason="DPOP is not supported by the Kind CI, yet",
    )
    def test_dpop_task_token_within_tes_task(self, request):
        """
        Run a task that obtains a DPoP-bound task token and uses it to hit a DPoP endpoint.
        """
        # upload the input file (python script that obtains and uses a task token)
        s3_path_prefix = self.get_unique_s3_prefix_per_test_case(request)
        script_file_name = "test_dpop_task_token_within_tes_task.py"
        self.gen3_workflow._perform_s3_action(
            "upload_file",
            filename=f"test_data/gen3_workflow/{script_file_name}",
            object_path=f"{s3_path_prefix}/{script_file_name}",
            s3_storage_config=self.s3_storage_config,
            expected_status=None,
        )

        # run the task
        body = {
            **base_tes_payload(request),
            "inputs": [
                {
                    "url": f"s3://{s3_path_prefix}/{script_file_name}",
                    "path": f"/work/{script_file_name}",
                },
            ],
            "outputs": [
                {
                    "path": f"/work/output.json",
                    "url": f"s3://{s3_path_prefix}/output.json",
                    "type": "FILE",
                }
            ],
            "executors": [
                {
                    "image": "python:3.13-slim",
                    "workdir": "/work",
                    "command": [
                        f"pip install 'gen3[dpop]' && python {script_file_name}"
                    ],
                    "env": {
                        "API_KEY": pytest.api_keys[VALID_USER]["api_key"],
                    },
                },
            ],
        }
        # this tag allows for quick lookup in the `script_file_name` python script
        body["tags"]["TEST_NAME"] = "test_dpop_task_token_within_tes_task"
        task_response = self.gen3_workflow.create_tes_task(
            request_body=body,
            user=VALID_USER,
        )
        task_id = task_response.get("id", None)
        assert task_id, f"Expected 'id' in response, but got: {task_response}"
        self.gen3_workflow.poll_until_task_reaches_expected_state(
            task_id=task_id,
            user=VALID_USER,
            expected_final_state="COMPLETE",
        )

        # check the output: the job should have been able to use a task token to hit the
        # gen3-workflow task listing endpoint
        response_s3_object = self.gen3_workflow.get_bucket_object_with_boto3(
            object_path=f"{s3_path_prefix}/output.json",
            s3_storage_config=self.s3_storage_config,
            user=VALID_USER,
        )

        output_content = json.loads(response_s3_object["Body"].read().decode("utf-8"))
        output_content.pop("next_page_token")
        assert output_content == {"tasks": [{"id": task_id, "state": "RUNNING"}]}

    @pytest.mark.skipif(
        gat.service_version_lower_than("fence", "2026.11", "15.0.0"),
        reason="Current fence version doesn't have the changes for this test",
    )
    @pytest.mark.skipif(
        "localhost" in pytest.hostname,
        reason="DPOP is not supported by the Kind CI, yet",
    )
    def test_reuse_dpop_task_token_within_tes_task(self, request):
        """
        Run a task that reuses an existing DPoP-bound task token generated on a different machine
        sand uses it to hit a DPoP endpoint (this should fail).
        """
        # upload the input file (python script that attempts to reuse a task token)
        s3_path_prefix = self.get_unique_s3_prefix_per_test_case(request)
        script_file_name = "test_reuse_dpop_task_token_within_tes_task.py"
        self.gen3_workflow._perform_s3_action(
            "upload_file",
            filename=f"test_data/gen3_workflow/{script_file_name}",
            object_path=f"{s3_path_prefix}/{script_file_name}",
            s3_storage_config=self.s3_storage_config,
            expected_status=None,
        )

        # run the task - pass the task token as env var
        with self.fence.get_token_and_gen3_url(
            VALID_USER, use_dpop=True, suffix=self.gen3_workflow.SERVICE_URL
        ) as (access_token, url):
            body = {
                **base_tes_payload(request),
                "inputs": [
                    {
                        "url": f"s3://{s3_path_prefix}/{script_file_name}",
                        "path": f"/work/{script_file_name}",
                    },
                ],
                "executors": [
                    {
                        "image": "python:3.13-slim",
                        "workdir": "/work",
                        "command": [
                            f"pip install 'gen3[dpop]' && python {script_file_name}"
                        ],
                        "env": {
                            "API_KEY": pytest.api_keys[VALID_USER]["api_key"],
                            "REUSED_TASK_TOKEN": access_token,
                        },
                    },
                ],
            }
            response = requests.post(
                url=f"{url}/ga4gh/tes/v1/tasks",
                headers={"Authorization": f"bearer {access_token}"},
                json=body,
            )
        if response.status_code != 200:
            _print_tes_apps_logs(with_arborist=response.status_code == 403)
        assert response.status_code == 200, response.text
        task_id = response.json().get("id", None)
        assert task_id, f"Expected 'id' in response, but got: {response}"

        # the script only runs successfully if it FAILS to reuse the task token (as expected)
        # NOTE: This is rejected by the DPoP proxy and should not even reach the Gen3 services.
        task_info = self.gen3_workflow.poll_until_task_reaches_expected_state(
            task_id=task_id,
            user=VALID_USER,
            expected_final_state="COMPLETE",
        )
        stdout = get_executor_log(task_info)["stdout"].strip()
        assert (
            "Refusing a request that did not present the task token. This proxy signs what it forwards, so only the process it was started for may use it."
            in stdout
        )
