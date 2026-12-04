import json
import os
import re
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional, Tuple

import boto3
import botocore.exceptions
import nextflow
import pytest
import requests
from botocore.config import Config
from services.fence import Fence
from utils import logger

# `main_account` and `user0_account` have access to create task tokens and use gen3-workflow
VALID_USER = "main_account"
OTHER_VALID_USER = "user0_account"
# `dummy_one` has access to create task tokens, but not to use gen3-workflow
INVALID_USER = "dummy_one"
# Clients with the `client_credentials` grant (see `test_data/test_setup/clients.csv`). They can
# be passed as the `user` parameter of the `Gen3Workflow` functions, to make the calls with a
# client token (not linked to a user) instead of a user token.
# `gen3-workflow-client` has access to use gen3-workflow, `gen3-workflow-client-no-access` does not
VALID_CLIENT = "gen3-workflow-client"
INVALID_CLIENT = "gen3-workflow-client-no-access"

S3_FOLDER_NAME = "integration-tests"
S3_FILE_NAME = "test-input.txt"


@dataclass(frozen=True)
class WorkflowStorageConfig:
    """
    Represents the storage configuration details required for working with the S3 bucket in Gen3Workflow.

    Attributes:
        bucket (str): The name of the S3 bucket.
        workdir (str): The full S3 URI for the working directory within the bucket.
        region (str): The AWS region where the S3 bucket is located.
    """

    bucket_name: str
    working_directory: str
    bucket_region: str

    @classmethod
    def from_dict(cls, data: dict) -> "WorkflowStorageConfig":
        """
        Creates an instance of StorageConfig from a dictionary.

        Args:
            data (dict): A dictionary containing storage configuration details.

        Returns:
            StorageConfig: An instance of the StorageConfig class.
        """
        required_keys = ["bucket", "workdir", "region"]

        # Ensure all required keys are present
        for key in required_keys:
            if key not in data:
                raise ValueError(f"Missing value for key: '{key}' in StorageConfig")

        return cls(
            bucket_name=data["bucket"],
            working_directory=data["workdir"],
            bucket_region=data["region"],
        )


def base_tes_payload(request):
    return {
        "name": request.node.name,
        "description": request.node.name,
        "tags": {"_IMAGE_PULL_POLICY": "IfNotPresent"},
    }


def get_executor_log(task_info):
    """
    Returns the first executor log entry of a TES task, asserting that it exists and has 'stdout'.
    """
    task_logs = task_info.get("logs", [])
    assert (
        len(task_logs) > 0 and len(task_logs[0].get("logs", [])) > 0
    ), f"Expected task logs to be present and have at least one log entry, but got: {task_logs}"
    executor_log = task_logs[0]["logs"][0]
    assert (
        "stdout" in executor_log
    ), f"Expected task log entry to have 'stdout', but got: {executor_log}"
    return executor_log


def _print_tes_apps_logs(describe_task_pods=False, with_arborist=False):
    apps = ["gen3-workflow", "funnel"]
    if with_arborist:
        apps.append("arborist")
    for app in apps:
        logger.info(f"********** {app} logs begin **********")
        cmd = [
            "kubectl",
            "-n",
            pytest.namespace,
            "logs",
            "-l",
            f"app={app}",
            "--all-containers",
            "--tail",
            "10" if app == "arborist" else "150",
        ]
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if result.returncode == 0:
            logger.info(result.stdout.decode("utf-8"))
        else:
            logger.info(
                f"Unable to get {app} logs: code {result.returncode}. Stderr: {result.stderr.decode('utf-8')}"
            )
        logger.info(f"********** {app} logs end **********")

    if describe_task_pods:
        # list the jobs in the JobsNamespace
        cmd = [
            "kubectl",
            "-n",
            f"workflow-pods-{pytest.namespace}",
            "get",
            "jobs",
        ]
        logger.info(f"********** {" ".join(cmd)} **********")
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if result.returncode == 0:
            logger.info(result.stdout.decode("utf-8"))
        else:
            logger.info(
                f"{" ".join(cmd)} failed: code {result.returncode}. Stderr: {result.stderr.decode('utf-8')}"
            )

        # list the pods in the JobsNamespace
        cmd = [
            "kubectl",
            "-n",
            f"workflow-pods-{pytest.namespace}",
            "get",
            "pods",
        ]
        logger.info(f"********** {" ".join(cmd)} **********")
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if result.returncode == 0:
            logger.info(result.stdout.decode("utf-8"))
        else:
            logger.info(
                f"{" ".join(cmd)} failed: code {result.returncode}. Stderr: {result.stderr.decode('utf-8')}"
            )

        # describe all the pods in the JobsNamespace
        cmd = [
            "kubectl",
            "-n",
            f"workflow-pods-{pytest.namespace}",
            "describe",
            "pod",
        ]
        logger.info(f"********** {" ".join(cmd)} **********")
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if result.returncode == 0:
            logger.info(result.stdout.decode("utf-8"))
        else:
            logger.info(
                f"{" ".join(cmd)} failed: code {result.returncode}. Stderr: {result.stderr.decode('utf-8')}"
            )

        # get logs for all the pods in the JobsNamespace
        cmd = [
            f"kubectl -n workflow-pods-{pytest.namespace} get pods -o name | xargs -I {{}} kubectl logs -n workflow-pods-{pytest.namespace} {{}} --all-containers"
        ]
        logger.info(f"********** {" ".join(cmd)} **********")
        result = subprocess.run(
            cmd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        )
        if result.returncode == 0:
            logger.info(result.stdout.decode("utf-8"))
        else:
            logger.info(
                f"{" ".join(cmd)} failed: code {result.returncode}. Stderr: {result.stderr.decode('utf-8')}"
            )


def _print_mountpoint_pod_logs(task_id, namespace="mount-s3"):
    """
    Prints the logs of the mountpoint pods associated with a TES task. The pods are
    identified by the annotation `s3.csi.aws.com/volume-id: s3-csi-<task-id>`.
    """
    volume_id = f"s3-csi-{task_id}"
    logger.info(f"********** mountpoint logs for task '{task_id}' begin **********")
    # annotations can't be used as selectors, so list all pods and filter them
    cmd = ["kubectl", "-n", namespace, "get", "pods", "-o", "json"]
    result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode != 0:
        logger.info(
            f"{" ".join(cmd)} failed: code {result.returncode}. Stderr: {result.stderr.decode('utf-8')}"
        )
        logger.info(f"********** mountpoint logs for task '{task_id}' end **********")
        return

    pod_names = [
        pod["metadata"]["name"]
        for pod in json.loads(result.stdout.decode("utf-8")).get("items", [])
        if (pod["metadata"].get("annotations") or {}).get("s3.csi.aws.com/volume-id")
        == volume_id
    ]
    if not pod_names:
        logger.info(
            f"No mountpoint pods found in namespace '{namespace}' with volume-id '{volume_id}'"
        )

    for pod_name in pod_names:
        cmd = ["kubectl", "-n", namespace, "logs", pod_name, "--all-containers"]
        logger.info(f"********** {" ".join(cmd)} **********")
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if result.returncode == 0:
            logger.info(result.stdout.decode("utf-8"))
        else:
            logger.info(
                f"Unable to get {pod_name} logs: code {result.returncode}. Stderr: {result.stderr.decode('utf-8')}"
            )
    logger.info(f"********** mountpoint logs for task '{task_id}' end **********")


class Gen3Workflow:
    def __init__(self):
        self.fence = Fence()
        self.BASE_URL = pytest.root_url
        # `SERVICE_URL` is only used for endpoints that do NOT require DPoP; the rest go through
        # the Gen3 SDK's DPoP proxy
        self.SERVICE_URL = "/workflows"

    ############################
    ##### Helper Functions #####
    ############################

    def is_dpop_required(self) -> bool:
        """
        Check whether this environment's gen3-workflow enforces DPoP (`DPOP_REQUIRED`), in which
        case a task can only be launched with a DPoP-bound token: an anonymous request to create a
        task is then rejected with a `dpop_required` error before any access check.
        """
        response = requests.post(
            f"{self.BASE_URL}{self.SERVICE_URL}/ga4gh/tes/v1/tasks"
        )
        try:
            return response.json().get("error") == "dpop_required"
        except ValueError:
            return False

    def _get_s3_client(
        self,
        access_token: str,
        proxy_url: str,
        s3_storage_config: WorkflowStorageConfig,
    ):
        """Creates and returns an S3 client."""
        return boto3.client(
            service_name="s3",
            aws_access_key_id=access_token,
            aws_secret_access_key="N/A",
            endpoint_url=f"{proxy_url}/s3",
            config=Config(region_name=s3_storage_config.bucket_region),
        )

    def _get_bucket_and_key(self, object_path: str) -> Tuple[str, str]:
        """Parses object_path into bucket and key."""
        # cleaner than using the string.split() method
        bucket, _, key = object_path.partition("/")
        return bucket, key

    def _perform_s3_action(
        self,
        action: str,
        object_path: str,
        s3_storage_config: WorkflowStorageConfig,
        user: str = VALID_USER,
        expected_status=200,
        content: str = "",
        filename: str = "",
        dest_object_path: str = "",
        range: int = 0,
        config=None,
    ):
        """Generic function for performing S3 actions like GET, PUT, DELETE through the gen3-workflow /s3 endpoint"""
        requires_dpop = action != "list"
        with self.fence.get_token_and_gen3_url(
            user, use_dpop=requires_dpop, suffix=self.SERVICE_URL
        ) as (
            access_token,
            url,
        ):
            client = self._get_s3_client(access_token, url, s3_storage_config)
            bucket, key = self._get_bucket_and_key(object_path)
            logger.info(
                f"Performing {action=} on {bucket=} and {key=}. More info: {user=} and content={content[:100]}{'[...]' if len(content) > 100 else ''}"
            )
            response = None
            try:
                if action == "list":
                    response = client.list_objects_v2(Bucket=bucket, Prefix=key)
                elif action == "get":
                    response = client.get_object(
                        Bucket=bucket,
                        Key=key,
                        Range=f"bytes=0-{range-1}" if range else "",
                    )
                elif action == "put":
                    response = client.put_object(
                        Bucket=bucket, Key=key, Body=content or ""
                    )
                elif action == "upload_file":
                    response = client.upload_file(
                        Filename=filename, Bucket=bucket, Key=key, Config=config
                    )
                elif action == "copy":
                    dest_bucket, dest_key = self._get_bucket_and_key(dest_object_path)
                    response = client.copy(
                        CopySource={"Bucket": bucket, "Key": key},
                        Bucket=dest_bucket,
                        Key=dest_key,
                        Config=config,
                    )
                elif action == "delete":
                    response = client.delete_object(Bucket=bucket, Key=key)
                else:
                    raise ValueError(f"Unsupported S3 action: {action}")
            except botocore.exceptions.ClientError as e:
                error_code = e.response.get("Error", {}).get("Code", "")
                _print_tes_apps_logs(with_arborist=error_code == "403")
                if error_code == "NoSuchKey":
                    response_status = 404
                elif error_code in ["Forbidden", "403"]:
                    response_status = 403
                elif error_code in ["Unauthorized", "401"]:
                    response_status = 401
                else:
                    logger.error(
                        f"Received an error from s3_client, expected status was {expected_status}. Error: {e.response}"
                    )
                    raise  # Reraise for other errors
            except Exception as e:
                _print_tes_apps_logs()
                logger.error(f"Received an error from s3_client. Error: {e}")
                raise
            else:
                response_status = (
                    response.get("ResponseMetadata", {}).get("HTTPStatusCode")
                    if response
                    else None
                )
        logger.debug(f"S3 {action.upper()} response:  {response}")
        assert (
            response_status == expected_status
        ), f"Expected {expected_status}, got {response_status} when making an s3 request to perform {action} action on {bucket=} and {key=}. Response: {response}"
        return response

    def poll_until_task_reaches_expected_state(
        self,
        task_id,
        user,
        expected_final_state,
        max_retries=30,
        poll_interval=15,
        use_dpop=False,
    ):
        """
        Polls the TES task status until it reaches a final state or exceeds max retries.

        :param task_id: ID of the TES task to poll.
        :param user: User credentials for authentication.
        :param expected_final_state: Final state, which this task is expected to return (e.g., {"COMPLETE", "FAILED"}).
        :param max_retries: Maximum number of polling attempts before giving up.
        :param poll_interval: Time in seconds between polling attempts.
        :return: Final task information if completed successfully.
        :raises Exception: If the task fails or does not complete in time.
        """
        transient_states = {"QUEUED", "INITIALIZING", "RUNNING"}
        final_states = {
            "COMPLETE",
            "FAILED",
            "EXECUTOR_ERROR",
            "CANCELED",
            "SYSTEM_ERROR",
        }
        logger.info(f"Monitoring task '{task_id}'")
        try:
            for attempt in range(1, max_retries + 1):
                task_info = self.get_tes_task(
                    task_id=task_id,
                    user=user,
                    expected_status=200,
                    use_dpop=use_dpop,
                )
                state = task_info.get("state")

                if state == expected_final_state:
                    logger.info(
                        f"TES task reached state '{state}', Response: {json.dumps(task_info, indent=2)}"
                    )
                    return task_info

                assert (
                    state not in final_states
                ), f"TES task reached a final state that is not the expected '{expected_final_state}'. Final state: {state}, Response: {json.dumps(task_info, indent=2)}"
                assert (
                    state in transient_states
                ), f"Unexpected TES task state '{state}' encountered. Response: {json.dumps(task_info, indent=2)}"

                logger.info(
                    f"Check {attempt}/{max_retries}: Task state is '{state}', retrying in {poll_interval}s..."
                )
                if attempt <= max_retries:
                    time.sleep(poll_interval)

            raise Exception(
                f"TES task did not reach a final state in time. Last known state: '{state}', Response: {json.dumps(task_info, indent=2)}"
            )
        except Exception:
            _print_tes_apps_logs(describe_task_pods=True)
            _print_mountpoint_pod_logs(task_id)
            raise

    #############################
    ##### /storage endpoint #####
    #############################

    def setup_storage(self, user: str = VALID_USER, expected_status=200) -> Dict:
        """Makes a GET request to the `/storage/setup` endpoint."""
        with self.fence.get_token_and_gen3_url(user, suffix=self.SERVICE_URL) as (
            access_token,
            url,
        ):
            storage_url = f"{url}/storage/setup"
            headers = (
                {
                    "Authorization": f"bearer {access_token}",
                }
                if user
                else {}
            )
            response = requests.get(url=storage_url, headers=headers)

        if response.status_code != expected_status:
            _print_tes_apps_logs(with_arborist=response.status_code == 403)
        assert (
            response.status_code == expected_status
        ), f"Expected {expected_status}, got {response.status_code} when making a GET request to {storage_url}: {response.text}"
        storage_info = response.json()
        assert isinstance(storage_info, dict), "Expected a valid JSON response"
        return storage_info

    def cleanup_user_bucket(
        self,
        user: str = VALID_USER,
        ignore_missing=True,
        delete_bucket=False,
        expected_status=204,
    ) -> None:
        """
        Makes a DELETE request to the `/storage/user-bucket/objects` endpoint.
        This endpoint is used to delete the objects in a user's bucket in the Gen3 Workflow service.
        Args:
            user (str): The user whose bucket is to be deleted. Defaults to VALID_USER.
            ignore_missing (bool): If True, suppress error when the bucket does not exist (i.e., 404).
            delete_bucket(bool): If True, the s3 bucket is also deleted along with the object by making a request to DELETE /storage/user-bucket
            expected_status (int): Expected successful status code (default: 204 No Content).
        Raises:
            AssertionError: If the response status code does not match the expected status.

        """
        with self.fence.get_token_and_gen3_url(user, suffix=self.SERVICE_URL) as (
            access_token,
            url,
        ):
            cleanup_url = (
                f"{url}/storage/user-bucket"
                if delete_bucket
                else f"{url}/storage/user-bucket/objects"
            )
            headers = (
                {
                    "Authorization": f"bearer {access_token}",
                }
                if user
                else {}
            )
            response = requests.delete(url=cleanup_url, headers=headers)

        # If ignore_missing is True, we allow 404 as a valid response status
        allowed_statuses = (
            [expected_status, 404] if ignore_missing else [expected_status]
        )
        if response.status_code not in allowed_statuses:
            _print_tes_apps_logs(with_arborist=response.status_code == 403)
        assert (
            response.status_code in allowed_statuses
        ), f"Expected one of {allowed_statuses}, got {response.status_code} when making a DELETE request to {cleanup_url}: {response.text}"

    ###############################################
    ###### /s3 endpoint and boto3 functions #######
    ###############################################

    def get_bucket_object_with_unsigned_request(
        self, object_path: str, user: str = VALID_USER, expected_status=401
    ):
        """Attempts to get an object without signing the request, expecting a failure."""
        with self.fence.get_token_and_gen3_url(
            user, use_dpop=True, suffix=self.SERVICE_URL
        ) as (access_token, url):
            s3_url = f"{url}/s3/{object_path}"
            headers = {"Authorization": f"bearer {access_token}"}
            response = requests.get(url=s3_url, headers=headers)
        assert (
            response.status_code == expected_status
        ), f"Expected {expected_status}, got {response.status_code} when attempting to make an unsigned GET request to {s3_url}: {response.text}"

    def get_bucket_object_with_boto3(
        self,
        object_path: str,
        s3_storage_config: WorkflowStorageConfig,
        user: str = VALID_USER,
        range: int = 0,
        expected_status=200,
    ):
        """
        Retrieves an S3 object.

        Args:
            object_path (str): object to retrieve
            s3_storage_config (WorkflowStorageConfig)
            user (str)
            range (int): range requests allow you to retrieve a specific portion (byte range) of an
                object instead of downloading the entire file. This parameter currently only
                supports getting the first N bytes (bytes 0 to `range`).
            expected_status (str)
        """
        return self._perform_s3_action(
            "get", object_path, s3_storage_config, user, expected_status, range=range
        )

    def list_bucket_objects_with_boto3(
        self,
        folder_path: str,
        s3_storage_config: WorkflowStorageConfig,
        user: str = VALID_USER,
        expected_status=200,
    ):
        """Retrieves a list of all S3 objects present in the given folder path."""
        response = self._perform_s3_action(
            "list", folder_path, s3_storage_config, user, expected_status
        )
        return response.get("Contents", [])

    def list_buckets_with_aws_cli(
        self,
        bucket_region: str,
        user: str = "main_account",
    ) -> list:
        """
        Runs `aws s3 ls` (i.e. ListBuckets) through the gen3-workflow `/s3` endpoint and returns
        the names of the buckets in the response.

        Why this exists: unlike the other S3 requests, gen3-workflow's `/s3` endpoint does not
        relay the ListBuckets request to AWS (which would list every bucket in the account).
        Instead, it returns a custom response that only contains the user's own bucket. We want
        to test that this custom response is correctly formatted and parsed when the request is
        made through the AWS CLI, which is what users run in practice.

        Like the other `list` S3 action, this does not require DPoP.
        """
        with self.fence.get_token_and_gen3_url(
            user, use_dpop=False, suffix=self.SERVICE_URL
        ) as (access_token, url):
            cmd = ["aws", "s3", "ls", "--endpoint-url", f"{url}/s3"]
            env = {
                **os.environ,
                "AWS_ACCESS_KEY_ID": access_token,
                "AWS_SECRET_ACCESS_KEY": "N/A",
                "AWS_DEFAULT_REGION": bucket_region,
                "AWS_SESSION_TOKEN": "",
            }
            logger.info(f"Running `{' '.join(cmd)}` for {user=}")
            result = subprocess.run(
                cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE
            )

        stdout = result.stdout.decode("utf-8")
        stderr = result.stderr.decode("utf-8")
        if result.returncode != 0:
            _print_tes_apps_logs(with_arborist="403" in stderr)
        assert (
            result.returncode == 0
        ), f"`aws s3 ls` failed with code {result.returncode}. Stdout: {stdout}. Stderr: {stderr}"
        logger.info(f"`aws s3 ls` output:\n{stdout}")

        # Each line looks like "2025-01-31 12:00:00 bucket-name"
        return [line.split()[-1] for line in stdout.splitlines() if line.strip()]

    def put_bucket_object_with_boto3(
        self,
        content: str,
        object_path: str,
        s3_storage_config: WorkflowStorageConfig,
        user: str = VALID_USER,
        expected_status=200,
    ):
        """Uploads an object to S3."""

        # Avoid adding `x-amz-checksum-crc32` data to the file contents
        # See https://github.com/boto/boto3/issues/4435
        os.environ["AWS_REQUEST_CHECKSUM_CALCULATION"] = "when_required"
        os.environ["AWS_RESPONSE_CHECKSUM_VALIDATION"] = "when_required"

        self._perform_s3_action(
            "put",
            object_path,
            s3_storage_config,
            user,
            expected_status,
            content=content,
        )

    def delete_bucket_object_with_boto3(
        self,
        object_path: str,
        s3_storage_config: WorkflowStorageConfig,
        user: str = VALID_USER,
        expected_status=200,
    ):
        """Deletes an object from S3."""
        self._perform_s3_action(
            "delete", object_path, s3_storage_config, user, expected_status
        )

    ######################################################
    ######### /ga4gh/tes/v1/ endpoint functions ##########
    ######################################################

    def create_tes_task(
        self, request_body: dict, user: str = VALID_USER, expected_status=200
    ) -> str:
        """
        Takes in a request body and returns a string containing the task_id
        """
        with self.fence.get_token_and_gen3_url(
            user, use_dpop=True, suffix=self.SERVICE_URL
        ) as (access_token, url):
            tes_task_url = f"{url}/ga4gh/tes/v1/tasks"
            headers = {"Authorization": f"bearer {access_token}"} if user else {}
            response = requests.post(
                url=tes_task_url,
                headers=headers,
                json=request_body,
            )
        if response.status_code != expected_status:
            _print_tes_apps_logs(with_arborist=response.status_code == 403)
        assert (
            response.status_code == expected_status
        ), f"Expected {expected_status}, got {response.status_code} when attempting to make a POST request to {tes_task_url}: {response.text}"
        return response.json()

    def list_tes_tasks(
        self, user: str = VALID_USER, expected_status=200, use_dpop=False
    ):
        """
        Takes in a request body and returns a list of task objects
        """
        with self.fence.get_token_and_gen3_url(
            user, use_dpop=use_dpop, suffix=self.SERVICE_URL
        ) as (
            access_token,
            url,
        ):
            tes_task_url = f"{url}/ga4gh/tes/v1/tasks"
            response = requests.get(
                url=tes_task_url,
                headers={"Authorization": f"bearer {access_token}"} if user else {},
            )
        if response.status_code != expected_status:
            _print_tes_apps_logs(with_arborist=response.status_code == 403)
        assert (
            response.status_code == expected_status
        ), f"Expected {expected_status}, got {response.status_code} when attempting to make a GET request to {tes_task_url}: {response.text}"
        return response.json()

    def get_tes_task(
        self,
        task_id: str,
        user: str = VALID_USER,
        expected_status=200,
        use_dpop=False,
    ):
        """
        Takes in a request body and returns a task object
        """
        with self.fence.get_token_and_gen3_url(
            user, use_dpop=use_dpop, suffix=self.SERVICE_URL
        ) as (
            access_token,
            url,
        ):
            tes_task_url = f"{url}/ga4gh/tes/v1/tasks/{task_id}?view=FULL"
            response = requests.get(
                url=tes_task_url,
                headers={"Authorization": f"bearer {access_token}"} if user else {},
            )
        if response.status_code != expected_status:
            _print_tes_apps_logs(with_arborist=response.status_code == 403)
        assert (
            response.status_code == expected_status
        ), f"Expected {expected_status}, got {response.status_code} when attempting to make a GET request to {tes_task_url}: {response.text}"
        return response.json()

    def cancel_tes_task(
        self, task_id: str, user: str = VALID_USER, expected_status=200
    ):
        """
        Takes in a request body and returns a task object which should have status 'CANCELING' or 'CANCELED'
        """
        with self.fence.get_token_and_gen3_url(user, suffix=self.SERVICE_URL) as (
            access_token,
            url,
        ):
            tes_task_url = f"{url}/ga4gh/tes/v1/tasks/{task_id}:cancel"
            response = requests.post(
                url=tes_task_url,
                headers={"Authorization": f"bearer {access_token}"} if user else {},
            )
        if response.status_code != expected_status:
            _print_tes_apps_logs(with_arborist=response.status_code == 403)
        assert (
            response.status_code == expected_status
        ), f"Expected {expected_status}, got {response.status_code} when attempting to make an POST request to {tes_task_url}: {response.text}"
        return response.json()

    def run_nextflow_workflow(
        self,
        workflow_dir: str,
        workflow_script: str,
        s3_working_directory: str,
        s3_region: str,
        user: str = VALID_USER,
        nextflow_config_file: str = None,
        params: Optional[dict] = None,
    ):
        """
        Runs a Nextflow workflow using the given workflow script and config file.

        Parameters:
            workflow_dir (str): Path to the directory containing the workflow.
            workflow_script (str): Filename of the main Nextflow script (e.g., main.nf).
            s3_working_directory (str): S3 URI for the working directory (e.g., s3://bucket/workdir).
            s3_region (str): S3 bucket region
            user (str): User context to run the workflow under.
            nextflow_config_file (optional; str): Path to the nextflow.config file.
            params: additional nextflow parameters

        Returns:
            str: Contents of the Nextflow log file (.nextflow.log).
        """
        params = params or {}
        original_cwd = Path.cwd()
        workflow_dir_path = Path(workflow_dir).resolve()

        try:
            os.chdir(workflow_dir_path)

            # Run the Nextflow workflow
            with self.fence.get_token_and_gen3_url(
                user, use_dpop=True, suffix=self.SERVICE_URL
            ) as (
                access_token,
                url,
            ):
                config_overrides = [
                    "process.executor = 'tes'",
                    "process.time = '20 min'",
                    # for some reason using `plugins.id` here throws `UnsupportedOperationException`
                    "plugins {id 'nf-ga4gh'}",
                    # "plugins.id = 'nf-ga4gh'",
                    f"tes.endpoint = '{url}/ga4gh/tes'",
                    f"tes.oauthToken = '{access_token}'",
                    "tes.timeout = 120",
                    "tes.tags._IMAGE_PULL_POLICY = 'IfNotPresent'",
                    f"aws.accessKey = '{access_token}'",
                    "aws.secretKey = 'N/A'",
                    f"aws.region = '{s3_region}'",
                    f"aws.client.endpoint = '{url}/s3'",
                    "aws.client.s3PathStyleAccess = true",
                    "aws.client.maxErrorRetry = 1",
                    f"workDir = '{s3_working_directory}'",
                    # this test tends to fail intermittently; improve stability with retries for now:
                    "process.errorStrategy = 'retry'",
                    "process.maxRetries = 2",
                ]
                with tempfile.NamedTemporaryFile(delete=True) as config_overrides_file:
                    config_overrides_file.write("\n".join(config_overrides).encode())
                    config_overrides_file.flush()

                    # TODO: Replace nextflow.run with nextflow.run_and_poll to add a timeout of 10 minutes
                    configs = [config_overrides_file.name]
                    if nextflow_config_file:
                        # load the config file 1st, and the overrides 2nd
                        configs.insert(0, nextflow_config_file)
                    execution = nextflow.run(
                        workflow_script,
                        configs=configs,
                        params=params,
                    )

            log_file_content = ""
            with open(".nextflow.log", "r") as log_file:
                log_file_content = log_file.read()
            if execution.status != "OK":
                _print_tes_apps_logs(describe_task_pods=True)
                for task_id in re.findall(
                    # e.g. "[TES] Created task with ID: dac45sp88r2s73a7f5bg, name: sayHello (3)"
                    r"\[TES\] Created task with ID: (\w+)",
                    log_file_content,
                ):
                    _print_mountpoint_pod_logs(task_id)
            assert (
                execution.status == "OK"
            ), f"Nextflow workflow execution failed with status: {execution.status} and log:\n{log_file_content}"

            return log_file_content
        finally:
            # Change back to the original working directory
            os.chdir(original_cwd)
