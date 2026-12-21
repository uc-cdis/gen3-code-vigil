import base64
import io
import json
import re
from contextlib import ExitStack, contextmanager, redirect_stdout
from unittest.mock import patch

import pytest
import requests
import utils.gen3_admin_tasks as gat
from gen3.auth import (
    Gen3Auth,
    Gen3AuthError,
    endpoint_from_token,
    get_access_token_with_client_credentials,
    remove_trailing_whitespace_and_slashes_in_url,
)
from gen3.dpop import dpop_proxy_context
from gen3.file import Gen3File
from pages.login import LoginPage
from pages.user_register import UserRegister
from playwright.sync_api import Page
from utils import logger
from utils.misc import retry
from utils.test_execution import screenshot


class Fence(object):
    def __init__(self):
        # Endpoints
        self.BASE_URL = f"{pytest.root_url}/user"
        self.ADMIN_FENCE_ENDPOINT = "/admin/user"
        self.API_CREDENTIALS_ENDPOINT = "/credentials/api"
        self.OAUTH_TOKEN_ENDPOINT = "/oauth2/token"
        self.DATA_UPLOAD_ENDPOINT = "/data/upload"
        self.DATA_ENDPOINT = "/data"
        self.DATA_DOWNLOAD_ENDPOINT = "/data/download"
        self.USER_ENDPOINT = "/user"
        self.VERSION_ENDPOINT = "/_version"
        self.AUTHORIZE_OAUTH2_CLIENT_ENDPOINT = "/oauth2/authorize"
        self.TOKEN_OAUTH2_CLIENT_ENDPOINT = "/oauth2/token"
        self.MULTIPART_UPLOAD_INIT_ENDPOINT = "/data/multipart/init"
        self.MULTIPART_UPLOAD_ENDPOINT = "/data/multipart/upload"
        self.MULTIPART_UPLOAD_COMPLETE_ENDPOINT = "/data/multipart/complete"
        self.GOOGLE_SA_KEYS_ENDPOINT = "/credentials/google/"
        # Locators
        self.CONSENT_AUTHORIZE_BUTTON = "//button[@id='yes']"
        self.CONSENT_CANCEL_BUTTON = "//button[@id='no']"
        self.CONSENT_CODE_ERROR_TEXT = "//div[@class='error-page__status-code-text']/h2"

    @retry(
        times=3,
        delay=20,
        exceptions=(
            AssertionError,
            Gen3AuthError,
        ),
    )
    def create_signed_url(
        self, id, user, expected_status, protocol=None, access_token=None
    ):
        """Creates a signed url for the requested id"""
        API_GET_FILE = self.DATA_DOWNLOAD_ENDPOINT
        url = API_GET_FILE + "/" + str(id)
        if protocol:
            url = f"{url}?protocol={protocol}"
        if user:
            auth = Gen3Auth(
                refresh_token=pytest.api_keys[user], endpoint=pytest.root_url
            )
            gen3file = Gen3File(auth_provider=auth)
            stdout_buffer = io.StringIO()
            try:
                with redirect_stdout(stdout_buffer):
                    response = gen3file.get_presigned_url(id, protocol)
                return response
            except Exception as e:
                response = stdout_buffer.getvalue()
                status_code = int(re.search(r"\b\d{3}\b", str(e)).group())
        elif access_token:
            response = requests.get(
                self.BASE_URL + url,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"bearer {access_token}",
                },
            )
            status_code = response.status_code
            response = response.content.decode()
        else:
            # Perform GET requests without authorization code
            response = requests.get(self.BASE_URL + url, auth={})
            status_code = response.status_code
            response = response.content.decode()
        logger.info(f"Status code: {status_code} - {response}")
        assert (
            expected_status == status_code
        ), f"Expected response {expected_status}, but got {status_code}"
        if status_code == 200:
            return json.loads(response)
        return response

    @retry(times=6, delay=10, exceptions=(AssertionError, Gen3AuthError))
    def create_bulk_signed_urls(
        self, guids, user=None, expected_status=200, access_token=None
    ):
        """Creates presigned urls for multiple GUIDs"""
        url = f"{self.DATA_DOWNLOAD_ENDPOINT}/bulk"

        payload = {"guids": guids}

        if user:
            auth = Gen3Auth(refresh_token=pytest.api_keys[user], endpoint=self.BASE_URL)
            response = requests.post(
                self.BASE_URL + url,
                json=payload,
                auth=auth,
            )
        elif access_token:
            response = requests.post(
                self.BASE_URL + url,
                json=payload,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"bearer {access_token}",
                },
            )
        else:
            response = requests.post(
                self.BASE_URL + url,
                json=payload,
            )

        logger.info("Status code : " + str(response.status_code))

        assert (
            expected_status == response.status_code
        ), f"Expected response {expected_status}, but got {response.status_code}"

        if response.status_code == 200:
            return response.json()
        return response

    def get_url_for_data_upload(self, file_name: str, user: str) -> dict:
        """Generate the url for uploading the data"""
        auth = Gen3Auth(refresh_token=pytest.api_keys[user], endpoint=self.BASE_URL)
        headers = {
            "Content-Type": "application/json",
        }
        response = requests.post(
            url=f"{self.BASE_URL}{self.DATA_UPLOAD_ENDPOINT}",
            data=json.dumps({"file_name": file_name}),
            auth=auth,
            headers=headers,
        )
        return response

    def get_url_for_data_upload_for_existing_file(self, guid: str, user: str) -> dict:
        auth = Gen3Auth(refresh_token=pytest.api_keys[user], endpoint=self.BASE_URL)
        response = auth.curl(path=f"{self.DATA_UPLOAD_ENDPOINT}/{guid}")
        return response

    @retry(times=12, delay=10, exceptions=(AssertionError,))
    def get_file(self, url: str) -> str:
        """Gets the file content from the presigned url"""
        response = requests.get(url=url)
        assert (
            response.status_code == 200
        ), f"Expected response was 200 but got {response.status_code}"
        return response.content.decode()

    def check_file_equals(self, signed_url_res: dict, file_content: str):
        """Gets the file file content and matches with the expected value"""
        assert "url" in signed_url_res.keys(), f"URL key is missing.\n{signed_url_res}"
        contents = self.get_file(signed_url_res["url"])
        assert (
            contents == file_content
        ), f"Data don't match.\n{contents}\n{file_content}"

    def delete_file(self, guid: str, user: str) -> int:
        """Deletes the file based on guid"""
        auth = Gen3Auth(refresh_token=pytest.api_keys[user], endpoint=pytest.root_url)
        gen3file = Gen3File(auth_provider=auth)
        response = gen3file.delete_file_locations(guid)
        return response.status_code

    def get_user_info(
        self, user: str = "main_account", access_token=None, expected_status=200
    ):
        """Get user info"""
        if access_token:
            user_info_response = requests.get(
                f"{self.BASE_URL}{self.USER_ENDPOINT}",
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"bearer {access_token}",
                },
            )
        else:
            auth = Gen3Auth(refresh_token=pytest.api_keys[user], endpoint=self.BASE_URL)
            access_token = auth.get_access_token()
            user_info_response = auth.curl(path=f"{self.USER_ENDPOINT}")
        assert (
            user_info_response.status_code == expected_status
        ), f"Expected status {expected_status} but got {user_info_response.status_code}"
        response_data = user_info_response.json()
        logger.debug(f"User info {response_data}")
        return response_data

    def get_user_tokens_with_client(
        self,
        page: Page,
        client_id: str,
        client_secret: str,
        user="main_account",
        scopes=(
            "openid+user+data+google_credentials+google_service_account+google_link"
        ),
    ):
        """Gets the user token for a given client"""
        login_page = LoginPage()
        logger.info("Logging in with mainAcct")
        login_page.go_to(page)
        login_page.login(page, user=user)

        url = self.get_consent_code(
            page=page,
            client_id=client_id,
            response_type="code",
            scopes=scopes,
            logged_in_user=pytest.users[user],
        )
        assert "code=" in url, f"{url} is missing code= substring"
        code = url.split("code=")[-1]
        response = self.get_token_with_auth_code(
            client_id, client_secret, code, "authorization_code"
        )
        return response

    def get_consent_code(
        self,
        page: Page,
        client_id,
        response_type,
        scopes,
        consent="ok",
        expect_code=True,
        client_email_id="basictestclient@example.org",
        logged_in_user="test@example.com",  # Fence helm chart has mock_default_user set to test@example.com
    ):
        """Gets the consent code"""
        url = f"{self.BASE_URL}{self.AUTHORIZE_OAUTH2_CLIENT_ENDPOINT}?response_type={response_type}&client_id={client_id}&redirect_uri={f'{pytest.root_url}'}&scope={scopes}"
        page.goto(url)
        page.wait_for_load_state("load")
        current_url = page.url
        if "/user/register" in current_url:
            logger.info(f"Registering User {client_email_id}")
            user_register = UserRegister()
            user_register.register_user(page, user_email=client_email_id)
        if expect_code:
            if consent == "cancel":
                page.locator(self.CONSENT_CANCEL_BUTTON).click()
            else:
                page.locator(self.CONSENT_AUTHORIZE_BUTTON).click()
                page.wait_for_url("**code=**")
            result_url = page.url
            login_page = LoginPage()
            login_page.validate_username(page, logged_in_user)
        else:
            text_from_page = page.locator(self.CONSENT_CODE_ERROR_TEXT).text_content()
            assert text_from_page in [
                "Unauthorized",
                "Bad Request",
            ], f"Expected Unauthorized or Bad Request, instead got {text_from_page}"
            result_url = page.url
        return result_url

    def get_token_with_auth_code(self, client_id, client_secret, code, grant_type):
        """Gets the access token with authroization code"""
        url = f"{self.BASE_URL}{self.TOKEN_OAUTH2_CLIENT_ENDPOINT}?code={code}&grant_type={grant_type}&redirect_uri=https%3A%2F%2F{pytest.hostname}"
        data = {
            "client_id": f"{client_id}",
            "client_secret": f"{client_secret}",
        }
        auth = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Basic {auth}",
        }
        response = requests.post(url=url, data=json.dumps(data), headers=headers)
        return response

    def assert_token_response(
        self, response, expected_status_code=200, validate_keys=True
    ):
        """Validates the token properties for a given api response/request"""
        assert (
            response.status_code == expected_status_code
        ), f"Expected status code 200 but got {response.status_code}"
        if validate_keys:
            for key in ["access_token", "expires_in", "id_token", "refresh_token"]:
                assert key in response.json(), f"{key} is missing in {response['data']}"

    def get_tokens_implicit_flow(
        self,
        page,
        client_id,
        response_type,
        scopes,
        consent="yes",
        expect_token=True,
        client_email_id="implicittestclient@example.org",
        logged_in_user="test@example.com",  # Fence helm chart has mock_default_user set to test@example.com
    ):
        """Gets the token from the UI"""
        url = f"{self.BASE_URL}{self.AUTHORIZE_OAUTH2_CLIENT_ENDPOINT}?response_type={response_type}&client_id={client_id}&redirect_uri=https://{pytest.hostname}&scope={scopes}&nonce=n-0S6_WzA2Mj"
        page.goto(url)
        page.wait_for_load_state("load")
        current_url = page.url
        if "/user/register" in current_url:
            logger.info(f"Registering User {client_email_id}")
            user_register = UserRegister()
            user_register.register_user(page, user_email=client_email_id)
        if expect_token:
            if page.locator(self.CONSENT_AUTHORIZE_BUTTON).is_visible():
                if consent == "cancel":
                    page.locator(self.CONSENT_CANCEL_BUTTON).click()
                else:
                    page.locator(self.CONSENT_AUTHORIZE_BUTTON).click()
                login_page = LoginPage()
                login_page.validate_username(page, logged_in_user)
        else:
            text_from_page = page.locator(self.CONSENT_CODE_ERROR_TEXT).text_content()
            assert (
                text_from_page == "Unauthorized"
            ), f"Expected Unauthorized, instead got {text_from_page}"
        screenshot(page, "GetTokensImplicitFlow")
        return page.url

    def initialize_multipart_upload(self, file_name, user):
        auth = Gen3Auth(refresh_token=pytest.api_keys[user], endpoint=self.BASE_URL)
        headers = {
            "Content-Type": "application/json",
        }
        response = requests.post(
            url=f"{self.BASE_URL}{self.MULTIPART_UPLOAD_INIT_ENDPOINT}",
            data=json.dumps({"file_name": file_name}),
            auth=auth,
            headers=headers,
        )
        assert (
            response.status_code == 201
        ), f"Expected status 201 but got {response.status_code}"
        return response.json()

    def get_url_for_multipart_upload(self, key, upload_id, part_number, user):
        auth = Gen3Auth(refresh_token=pytest.api_keys[user], endpoint=self.BASE_URL)
        headers = {
            "Content-Type": "application/json",
        }
        response = requests.post(
            url=f"{self.BASE_URL}{self.MULTIPART_UPLOAD_ENDPOINT}",
            data=json.dumps(
                {"key": key, "uploadId": upload_id, "partNumber": part_number}
            ),
            auth=auth,
            headers=headers,
        )
        assert (
            response.status_code == 200
        ), f"Expected status 200 but got {response.status_code}"
        return response.json()

    def complete_multipart_upload(self, key, upload_id, parts, user):
        headers = {
            "Content-Type": "application/json",
        }
        auth = Gen3Auth(refresh_token=pytest.api_keys[user], endpoint=self.BASE_URL)
        response = requests.post(
            url=f"{self.BASE_URL}{self.MULTIPART_UPLOAD_COMPLETE_ENDPOINT}",
            data=json.dumps({"key": key, "uploadId": upload_id, "parts": parts}),
            auth=auth,
            headers=headers,
        )
        return response.status_code

    def upload_file_using_presigned_url(self, presigned_url, file_data, file_size):
        headers = {"Content-Length": str(file_size)}
        if isinstance(file_data, dict):
            response = requests.put(url=presigned_url, data=file_data, headers=headers)
        else:
            response = requests.put(
                url=presigned_url, data=open(file_data, "rb"), headers=headers
            )
        assert (
            response.status_code == 200
        ), f"Upload to S3 didn't happen properly. Status code : {response.status_code}"

    def upload_data_using_presigned_url(self, presigned_url, file_data):
        response = requests.put(url=presigned_url, data=file_data)
        assert (
            response.status_code == 200
        ), f"Upload to S3 didn't happen properly. Status code : {response.status_code}"
        return response.headers["ETag"].strip('"')

    @retry(times=30, delay=10, exceptions=(AssertionError))
    def wait_upload_file_updated_from_indexd_listener(self, indexd, file_node):
        logger.info(f"Waiting for uploaded file '{file_node.did}' to be updated")
        response = indexd.get_record(file_node.did)
        indexd.file_equals(res=response, file_record=file_node)
        return response

    def create_api_key(self, scope, page, token=None):
        login_page = LoginPage()
        if not token:
            # Login with main_account user and get the access_token
            logger.info("Logging in with mainAcct")
            login_page.go_to(page)
            token = login_page.login(page)["value"]
        data = {
            "scope": scope,
        }
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": f"bearer {token}",
        }
        res = requests.post(
            url=f"{self.BASE_URL}{self.API_CREDENTIALS_ENDPOINT}/",
            json=data,
            headers=headers,
        )
        return res, token

    def delete_api_key(self, api_key, token, page):
        login_page = LoginPage()
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": f"bearer {token}",
        }
        res = requests.delete(
            url=f"{self.BASE_URL}{self.API_CREDENTIALS_ENDPOINT}/{api_key}",
            headers=headers,
        )
        assert (
            res.status_code == 204
        ), f"Expected status code 204 but got {res.status_code}"
        login_page.logout(page)

    def get_version(self, user="main_account"):
        """Get fence version"""
        auth = Gen3Auth(refresh_token=pytest.api_keys[user], endpoint=self.BASE_URL)
        response = auth.curl(path=f"{self.VERSION_ENDPOINT}")
        assert (
            response.status_code == 200
        ), f"Expected status code 200 but got {response.status_code}"
        assert "version" in response.json().keys()
        return response.json()["version"]

    def get_google_sa_keys(self, page, user="main_account"):
        """Get the Google SA keys for given user"""
        # Token returned from API key doesnt have Google scope, so login from UI
        login_page = LoginPage()
        login_page.go_to(page)
        token = login_page.login(page, user=user)["value"]
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"bearer {token}",
        }
        response = requests.get(
            f"{self.BASE_URL}{self.GOOGLE_SA_KEYS_ENDPOINT}", headers=headers
        )
        return response.json()["access_keys"], token

    def delete_google_sa_keys(self, page, user="main_account"):
        """Deletes the Google SA keys for given user"""
        list_sa_keys, token = self.get_google_sa_keys(page=page, user=user)
        headers = {
            "Authorization": f"bearer {token}",
            "Content-Type": "application/json",
        }
        for key_item in list_sa_keys:
            sa_key = key_item["name"].split("/")[-1]
            delete_resp = requests.delete(
                f"{self.BASE_URL}/{self.GOOGLE_SA_KEYS_ENDPOINT}/{sa_key}",
                headers=headers,
            )
            logger.info(
                f"Deleted a key for {pytest.users[user]} and got response {delete_resp.status_code}"
            )

    def verify_authorized_username(self, verify_username, user="main_account"):
        """verifies a username using fence admin endpoint"""
        logger.info(f"Verifying {verify_username} is authorized")
        auth = Gen3Auth(refresh_token=pytest.api_keys[user], endpoint=self.BASE_URL)
        response = auth.curl(
            path=f"{self.ADMIN_FENCE_ENDPOINT}/{pytest.users[verify_username]}"
        )
        return response

    def create_user(self, username, user="main_account"):
        """creates a username using fence admin endpoint"""
        logger.info(f"Creating {username}")
        auth = Gen3Auth(refresh_token=pytest.api_keys[user], endpoint=self.BASE_URL)
        headers = {
            "Content-Type": "application/json",
        }
        data = {"username": pytest.users[username], "email": pytest.users[username]}
        response = requests.post(
            url=f"{self.BASE_URL}{self.ADMIN_FENCE_ENDPOINT}",
            data=json.dumps(data),
            auth=auth,
            headers=headers,
        )
        return response

    def deactivate_user(self, username, user="main_account"):
        """deactivates a username using fence admin endpoint"""
        logger.info(f"Deactivating {username}")
        auth = Gen3Auth(refresh_token=pytest.api_keys[user], endpoint=self.BASE_URL)
        url = (
            f"{self.BASE_URL}{self.ADMIN_FENCE_ENDPOINT}/{pytest.users[username]}/soft"
        )
        response = requests.delete(url=url, auth=auth)
        return response

    def reactivate_fence_user(self, username, user="main_account"):
        """activates a username using fence admin endpoint"""
        logger.info(f"Reactivaing {username}")
        auth = Gen3Auth(refresh_token=pytest.api_keys[user], endpoint=self.BASE_URL)
        url = f"{self.BASE_URL}{self.ADMIN_FENCE_ENDPOINT}/{pytest.users[username]}/reactivate"
        response = requests.post(url=url, auth=auth)
        return response

    @contextmanager
    def get_dpop_bound_task_token(
        self, token_type, user="main_account", expires_in=None, expected_status_code=200
    ):
        """
        Use the Gen3 SDK's DPoP proxy to obtain a DPoP-bound task token from Fence.
        This requires `DPOP_ENABLED: true` in the Fence configuration.

        If `expires_in` is None, the `expires_in` parameter is omitted from the request
        and Fence uses the configured default lifetime for this task token type.

        Returns:
            tuple (task token, proxy URL)

        Usage:
            with fence.get_dpop_bound_task_token("WORKFLOW") as (task_token, proxy_url):
                url = f"{proxy_url}/..."
                res = requests.get(url, headers={"Authorization": f"bearer {task_token}"})
        """
        auth = Gen3Auth(refresh_token=pytest.api_keys[user], endpoint=pytest.root_url)
        token, url = None, None
        with ExitStack() as stack:
            try:
                task_token, proxy_port = stack.enter_context(
                    dpop_proxy_context(
                        auth=auth,
                        task_token_type=token_type,
                        task_token_expiration=expires_in,
                    )
                )
                token, url = task_token, f"http://127.0.0.1:{proxy_port}"
            except Exception as e:
                if expected_status_code == 200:
                    logger.error(
                        f"Unable to get a '{token_type}' task token for '{user}': {e}"
                    )
                    raise
                assert f"[{expected_status_code}]" in str(e)
            else:
                assert (
                    expected_status_code == 200
                ), f"Should not have been able to obtain a task token; expected status code {expected_status_code}"
            yield token, url

    @contextmanager
    def get_token_and_gen3_url(
        self, user: str = "main_account", use_dpop=False, suffix=""
    ):
        """
        Helper function that patches `Gen3Auth.get_access_token` to allow running tests against a
        local cluster and that uses the SDK's DPoP proxy when needed. Depending on whether DPoP is
        used or not, returns the DPoP proxy URL or the direct URL to the appropriate Gen3 service.

        When running the tests against a local cluster:
        - Fence's `BASE_URL` is set to `http://fence-service.<namespace>.svc.cluster.local`, so
          API keys and access tokens have that as their issuer. This allows other pods in the
          cluster to reach Fence to validate tokens.
        - However, the tests cannot reach this URL from outside the cluster. The cluster is
          exposed at `http://localhost:8000` and that's where the tests can reach Fence to obtain
          access tokens.
        - The SDK's `endpoint_from_token` method extracts the endpoint from the API key. We mock
          this method to return `http://localhost:8000` instead of `http://fence-service.
          <namespace>.svc.cluster.local` so `Gen3Auth` knows to reach Fence there.
        - Note: Setting Fence's `BASE_URL` to `http://localhost:8000` would fix this on the tests
          side, but other pods in the cluster would not be able to reach Fence to validate tokens
          (because within a container, localhost refers to the container itself).
        - Note: This mocking would not work for DPoP-bound tokens, since the URL (`htu`) is
          validated. The most straightforward way around this is to set `DPOP_ENABLED: false` in
          the local cluster's fence and gen3-workflow configs.

        Usage:
            with fence.get_token_and_gen3_url(user, use_dpop=False, suffix="/workflows") as
            (access_token, url):
                resp = requests.get(url, headers={"Authorization": f"bearer {access_token}"})

        Args:
            user (str): name of a test user, or name of a test client (see `pytest.clients`) to
                obtain a token through the `client_credentials` flow instead. If None, the call
                is anonymous.
            use_dpop (bool): if True, this function simply proxies to `get_dpop_bound_task_token`.
                If False, it uses the SDK to obtain a generic access token. If False and running in
                a local cluster, the SDK is patched as described above. Ignored for clients: see
                `get_client_credentials_token`.
            suffix (str): if `use_dpop` is False or the call is anonymous, the returned URL is
                `<Gen3 env URL><suffix>`. If `use_dpop` is True, this parameter is ignored.

        Returns:
            tuple (access token, Gen3 URL)
        """
        gen3_url = pytest.root_url
        is_local_cluster = "localhost" in gen3_url

        if not user:
            yield None, f"{gen3_url}{suffix}"
            return

        if user in pytest.clients:
            yield self.get_client_credentials_token(user), f"{gen3_url}{suffix}"
            return

        if use_dpop:
            if is_local_cluster:
                logger.info(
                    "Running in a local cluster: falling back to a generic non-DPoP token. Warning: this flow requires DPoP to be disabled in fence and gen3-workflow"
                )
            elif gat.service_version_lower_than("fence", "2026.10", "13.4.0"):
                logger.info("Pre-DPoP Fence: falling back to a generic non-DPoP token")
            else:
                with self.get_dpop_bound_task_token("WORKFLOW", user) as (
                    access_token,
                    proxy_url,
                ):
                    yield access_token, proxy_url
                    return

        with patch("gen3.auth.endpoint_from_token") as endpoint_from_token_mock:
            auth = Gen3Auth(refresh_token=pytest.api_keys[user], endpoint=gen3_url)
            if is_local_cluster:
                endpoint_from_token_mock.return_value = (
                    remove_trailing_whitespace_and_slashes_in_url(gen3_url)
                )
            else:  # otherwise, no mocking
                endpoint_from_token_mock.side_effect = lambda x: endpoint_from_token(x)

            try:
                access_token = auth.get_access_token()
            except Exception:
                logger.info("Failed to get access token with Gen3Auth")
                raise
            yield access_token, f"{gen3_url}{suffix}"

    def get_client_credentials_token(self, client_name, scopes="openid user"):
        """
        Obtain an access token for a test client through the `client_credentials` flow. Such a
        token is not linked to a user: it has no `sub` claim, and the client is identified by the
        `azp` claim (client ID).

        Fence only issues DPoP-bound tokens in exchange for a user's API key, so a client token is
        never DPoP-bound: it is a plain bearer token, to be used directly against the Gen3 URL.

        Args:
            client_name (str): name of a `client_credentials` client in `pytest.clients`
            scopes (str): space-separated list of scopes to request

        Returns:
            str: access token
        """
        client = pytest.clients[client_name]
        return get_access_token_with_client_credentials(
            endpoint=pytest.root_url,
            client_credentials=(client["client_id"], client["client_secret"]),
            scopes=scopes,
        )

    def revoke_token(self, token):
        """Adds a token to Fence's denylist"""
        res = requests.post(
            f"{self.BASE_URL}/oauth2/revoke",
            headers={"Authorization": f"bearer {token}"},
            data={"token": token},
        )
        assert res.status_code == 200, res.text
