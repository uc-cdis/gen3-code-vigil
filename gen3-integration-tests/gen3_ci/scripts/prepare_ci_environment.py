import json
import os
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

import boto3
import requests
from dotenv import load_dotenv
from utils import HELM_SCRIPTS_PATH_OBJECT, TEST_DATA_PATH_OBJECT, logger, test_setup
from utils.misc import retry

load_dotenv()
CLOUD_AUTO_BRANCH = os.getenv("CLOUD_AUTO_BRANCH")


def wait_for_quay_build(repo, tag):
    """
    Wait for the branch image to be ready for testing.
    Used in service PRs.
    `repo` is a quay repo name, or a comma-separated list of them for GitHub
    repos that build several images; all of them must have the tag.
    """
    if os.getenv("SKIP_QUAY_BUILD") == "true":
        logger.info("[wait_for_quay_build] Skipped")
        return "success"
    if os.getenv("QUAY_ORG"):
        quay_org = os.getenv("QUAY_ORG").replace('"', "")
    else:
        quay_org = "cdis"
    repo_image_status = {}
    quay_url_org = f"https://quay.io/api/v1/repository/{quay_org}"
    commit_time = datetime.strptime(os.getenv("COMMIT_TIME"), "%Y-%m-%dT%H:%M:%SZ")
    max_tries = 60  # (max_tries/2) Minutes to wait for image
    found = False
    i = 0
    repo_list = repo.split(",")
    logger.info(f"[wait_for_quay_build] Repo - {quay_org}/{repo}, image - {tag}")
    while not found and i < max_tries:
        for repo_item in repo_list:
            logger.info(
                f"[wait_for_quay_build] Waiting for image '{quay_org}/{repo_item}:{tag}' to be built in quay"
            )
            url = f"{quay_url_org}/{repo_item}/tag/?specificTag={tag}"
            res = requests.get(url)
            if res.status_code == 200:
                branch_images = [x for x in res.json()["tags"] if x["name"] == tag]
                if len(branch_images) >= 1:
                    image = branch_images[0]
                    image_time = datetime.utcfromtimestamp(image["start_ts"])
                    if image_time > commit_time:
                        repo_image_status[repo_item] = True
                    else:
                        # the tag exists but is too old
                        logger.info(
                            f"[wait_for_quay_build] Found an older '{quay_org}/{repo_item}:{tag}' image, waiting..."
                        )
                        repo_image_status[repo_item] = False
                else:
                    # the tag does not exist
                    repo_image_status[repo_item] = False
            else:
                logger.error(
                    f"[wait_for_quay_build] Got an error response from '{url}': {res.status_code} {res.text}"
                )
                if res.status_code == 401 or res.status_code >= 500:
                    return "failure"
                repo_image_status[repo_item] = False
        i += 1
        if i < max_tries:
            time.sleep(30)
        found = all(repo_image_status.values())
    if found:
        logger.info(f"[wait_for_quay_build] Found image '{quay_org}/{repo_item}:{tag}'")
        return "success"
    if not found:
        logger.error(
            f"[wait_for_quay_build] Image with tag '{tag}' was not found in repo '{quay_org}/{repo}' after {max_tries} min"
        )
        return "failure"


def wait_for_private_build(image_repository: str, tag: str) -> bool:
    """
    Wait for the branch image to be pushed to a private registry.

    Used in service PRs from private repos, whose images never reach Quay. Only Amazon
    ECR registries are supported right now.

    Args:
        image_repository (str): Full image repository, without the tag, such as
            `707767160287.dkr.ecr.us-east-1.amazonaws.com/gen3/fence`.
        tag (str): Image tag to wait for.

    Returns:
        bool: True once the tag was pushed after the PR's head commit. False if it wasn't
            within 30 minutes, for an unsupported registry, or for any registry error other
            than the tag not existing yet.
    """
    # Set by the PR's `skip-quay-build` label, which skips waiting for the branch image in any
    # registry
    if os.getenv("SKIP_QUAY_BUILD") == "true":
        logger.info("[wait_for_private_build] Skipped")
        return True

    host, _, repository_name = image_repository.partition("/")
    ecr_host = re.fullmatch(r"(\d+)\.dkr\.ecr\.([a-z0-9-]+)\.amazonaws\.com", host)
    if not ecr_host or not repository_name:
        logger.error(
            f"[wait_for_private_build] Unsupported private image repository '{image_repository}', only Amazon ECR is supported right now"
        )
        return False

    account_id, region = ecr_host.groups()
    ecr = boto3.client("ecr", region_name=region)
    commit_time = datetime.strptime(
        os.getenv("COMMIT_TIME"), "%Y-%m-%dT%H:%M:%SZ"
    ).replace(tzinfo=timezone.utc)

    # Minutes to wait for image
    max_tries = 30
    for i in range(max_tries):
        logger.info(
            f"[wait_for_private_build] Waiting for image '{image_repository}:{tag}' to be pushed"
        )
        try:
            images = ecr.describe_images(
                registryId=account_id,
                repositoryName=repository_name,
                imageIds=[{"imageTag": tag}],
            )["imageDetails"]
        except ecr.exceptions.ImageNotFoundException:
            images = []
        except Exception as e:
            logger.error(
                f"[wait_for_private_build] Could not look up '{image_repository}:{tag}': {e}"
            )
            return False

        if images and images[0]["imagePushedAt"] > commit_time:
            logger.info(
                f"[wait_for_private_build] Found image '{image_repository}:{tag}'"
            )
            return True

        if images:
            logger.info(
                f"[wait_for_private_build] Found an older '{image_repository}:{tag}' image, waiting..."
            )

        if i < max_tries - 1:
            time.sleep(60)

    logger.error(
        f"[wait_for_private_build] Image '{image_repository}:{tag}' was not pushed after {max_tries} min"
    )
    return False


def setup_env_for_helm(arguments):
    file_name = "setup_ci_env.sh"
    file_path = HELM_SCRIPTS_PATH_OBJECT / file_name
    logger.info(f"[setup_env_for_helm] File path: {file_path}")
    logger.info(f"[setup_env_for_helm] Argument: {arguments}")
    try:
        result = subprocess.run(
            [file_path] + arguments, capture_output=True, text=True, timeout=2100
        )
    except subprocess.TimeoutExpired as e:
        logger.info(f"{file_name} script timed out. Logs (stderr):")
        for line in e.stderr.split(b"\n"):
            logger.info(line)
        logger.info("------------------------")
        logger.info(f"{file_name} script timed out. Logs (stdout):")
        for line in e.stdout.split(b"\n"):
            logger.info(line)
        return "failure"

    msg = "executed successfully" if result.returncode == 0 else "execution failed"
    logger.info(f"{file_name} script {msg}. Logs (stderr):")
    logger.info(result.stderr)
    logger.info("------------------------")
    logger.info(f"{file_name} script {msg}. Logs (stdout):")
    logger.info(result.stdout)

    return "SUCCESS" if result.returncode == 0 else "failure"


def modify_env_for_service_pr(namespace, service, tag, image_repository=""):
    """
    Change the image tag for the service under test in the test env's manifest
    Also change its image repository, if `image_repository` is set
    Roll the environment
    Run usersync
    `service` is a quay repo name, or a comma-separated list of them for GitHub
    repos that build several images; each one gets its image tag set to `tag`.
    """
    helm_branch = os.getenv("HELM_BRANCH")
    ci_default_manifest = (
        f"{os.getenv('GH_WORKSPACE')}/gen3-gitops-ci/ci/default/values"
    )
    helm_service_names = {
        "audit-service": "audit",
        "gen3_ai_model_repo": "gen3-ai-model-repo",
        "gen3_embeddings": "gen3-embeddings",
        "tube": "etl",
        "data-portal": "portal",
        "metadata-service": "metadata",
        "workspace-token-service": "wts",
    }
    helm_services = ",".join(
        helm_service_names.get(item, item) for item in service.split(",")
    )
    arguments = [
        namespace,
        "service-env-setup",
        helm_branch,
        ci_default_manifest,
        helm_services,
        tag,
        image_repository,
    ]
    return setup_env_for_helm(arguments)


def modify_env_for_manifest_pr(namespace, updated_folder, repo):
    """
    Change the image tags for the services under test in the test env's manifest
    Copy the required files like gitops.json, etlmapping.yaml, etc
    Roll the environment
    Run usersync
    """
    helm_branch = os.getenv("HELM_BRANCH")
    ci_default_manifest = (
        f"{os.getenv('GH_WORKSPACE')}/gen3-gitops-ci/ci/default/values"
    )
    target_manifest_path = f"{os.getenv('GH_WORKSPACE')}/{updated_folder}/values"

    arguments = [
        namespace,
        "manifest-env-setup",
        helm_branch,
        ci_default_manifest,
        target_manifest_path,
        # updated_folder,
    ]
    return setup_env_for_helm(arguments)


def modify_env_for_test_repo_pr(namespace):
    """
    We can use the test env's manifest as-is (all services point to master branch)
    Roll the environment
    Run usersync
    """
    helm_branch = os.getenv("HELM_BRANCH")
    ci_default_manifest = (
        f"{os.getenv('GH_WORKSPACE')}/gen3-gitops-ci/ci/default/values"
    )
    arguments = [
        namespace,
        "test-env-setup",
        helm_branch,
        ci_default_manifest,
    ]
    return setup_env_for_helm(arguments)


@retry(times=10, delay=30, exceptions=(Exception))
def generate_api_keys_for_test_users():
    cmd = [
        (HELM_SCRIPTS_PATH_OBJECT / "generate_api_keys.sh"),
        (TEST_DATA_PATH_OBJECT / "test_setup" / "users.csv"),
        os.getenv("HOSTNAME_PROTOCOL"),
        os.getenv("HOSTNAME"),
        os.getenv("NAMESPACE"),
    ]
    result = subprocess.run(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    if result.returncode == 0:
        logger.info(result.stdout.strip().replace("'", ""))
        return "SUCCESS"
    else:
        logger.info(result.stdout)
        raise Exception(
            f"[generate_api_keys_for_test_users] Got error: {result.stderr}"
        )


def prepare_ci_environment(namespace):
    """Calls other functions in this module depending on the type of repo under test"""
    repo = os.getenv("REPO")
    repo_full_name = os.getenv("REPO_FN")
    # if quay repo name is different from github repo name, or the github repo
    # builds several images (comma-separated, e.g. "gen3_embeddings,gen3_ai_model_repo")
    if os.getenv("QUAY_REPO"):
        quay_repo = os.getenv("QUAY_REPO").replace('"', "")
    else:
        quay_repo = repo

    if repo in ("gen3-code-vigil"):  # Test repos
        result = modify_env_for_test_repo_pr(namespace)
        assert result.lower() == "success"
    # Helm charts - test with master branch of all services
    elif repo in ("gen3-helm") or repo_full_name in (
        "calypr/helm-charts",
        "uc-cdis/ohsu-funnel-helm-charts",
    ):
        result = modify_env_for_test_repo_pr(namespace)
        assert result.lower() == "success"
    elif repo in ("data-simulator", "gen3sdk-python"):
        # For these repos we deploy the default configuration and change the dependencies
        result = modify_env_for_test_repo_pr(namespace)
        assert result.lower() == "success"
    elif repo in ("cdis-manifest", "gitops-qa", "gen3-gitops"):  # Manifest repos
        updated_folders = os.getenv("SOURCE_CONFIG", "").split(",")
        updated_folder = updated_folders[0] if updated_folders else ""
        if len(updated_folders) == 1 and updated_folders[0] == "":
            logger.info("No folders were updated. Skipping tests...")
            # Update SKIP_TESTS to true in GITHUB_ENV
            with open(os.getenv("GITHUB_ENV"), "a") as f:
                f.write("SKIP_TESTS=true\n")
            return
        elif (
            "cluster-values" in updated_folder
            or "cluster-level-resources" in updated_folder
        ):
            logger.info(
                "This PR is changing cluster-values/cluster-level-resources folder which is not testable"
            )
            # Update SKIP_TESTS to true in GITHUB_ENV
            with open(os.getenv("GITHUB_ENV"), "a") as f:
                f.write("SKIP_TESTS=true\n")
            return
        elif len(updated_folders) > 1:
            # Raise Error if more than 1 folder is updated per PR
            raise Exception(
                "More than 1 folder updated, please update only 1 folder per PR..."
            )
        logger.info(f"Setting up env using folder: {updated_folder}")
        result = modify_env_for_manifest_pr(namespace, updated_folder, repo)
        assert result.lower() == "success"
    else:  # Service repos
        quay_tag = (
            os.getenv("BRANCH").replace("(", "_").replace(")", "_").replace("/", "_")
        )
        # Private repos never push to Quay: their branch images are in PRIVATE_IMAGE_REGISTRY
        # under the same name as the public Quay repo
        private_test = os.getenv("PRIVATE_TEST") == "true"
        image_repository = (
            f"{os.getenv('PRIVATE_IMAGE_REGISTRY')}/{quay_repo}" if private_test else ""
        )
        tags = [quay_tag]
        # commons-frontend-app builds an additional image for ci config
        if quay_repo == "commons-frontend-app":
            tags.append(f"{quay_tag}_test")
        for tag in tags:
            if private_test:
                assert wait_for_private_build(image_repository, tag)
            else:
                assert wait_for_quay_build(quay_repo, tag).lower() == "success"
        result = modify_env_for_service_pr(
            namespace, quay_repo, quay_tag, image_repository
        )
        assert result.lower() == "success"

    return result


if __name__ == "__main__":
    result = prepare_ci_environment(os.getenv("NAMESPACE"))
    logger.info(f"Result: {result}")
