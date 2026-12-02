"""
This is Workspaces(plural) test
"""

import os
import textwrap

import pytest
from pages.login import LoginPage
from pages.workspaces import WorkspacesPage
from playwright.sync_api import expect
from utils import logger
from utils.test_execution import screenshot


@pytest.fixture()
def page_setup(page):
    yield page
    page.close()


@pytest.mark.skipif(
    "workspace-proxy" not in pytest.deployed_services,
    reason="workspace-proxy service is not running on this environment",
)
@pytest.mark.skipif(
    "frontend-framework" not in pytest.deployed_services,
    reason="WorkSpaces(plural) runs only on frontend-framework",
)
@pytest.mark.workspaces
@pytest.mark.frontend
class TestWorkspacesPage:
    def test_launch_and_run_command_in_workspaces(self, page_setup):
        """
        Scenario: Launch the new jupyterlite workspace from workspaces page
        Steps:
            1. Login with main_acct (main_account) user
            2. Launch workspaces
            3. Launch Jupyter lite pyodide notebook and install 'requests' Python library

        We are verifying successful launch of the free version of the jupyter lite workspace from the workspaces page by
        launching the python(pyodide) notebook and install the 'requests' library. Currently, the Jupyter lite notebook
        comes only in pdp and vadc commons.
        """
        workspaces_page = WorkspacesPage()
        login_page = LoginPage()
        logger.info("# Logging in with mainAcct")
        login_page.go_to(page_setup)
        # login with main_account user
        login_page.login(page_setup)
        # navigates to workspaces(plural) page
        workspaces_page.go_to(page_setup)
        # launches the workspaces jupyter lite free version
        workspaces_page.launch_workspaces(page_setup)
        # opens the python(pyodide) notebook
        workspaces_page.open_python_pyodide_notebook(page_setup)
        # Command to run in the python pyodide notebook.
        command = textwrap.dedent("""\
            import micropip
            await micropip.install("requests")
            import requests
            print(requests.__version__)
            """)

        # running the python pyodide command
        result = workspaces_page.run_pyodide_command_in_notebook(page_setup, command)
        logger.info("Running command in jupyter lite python pyodide notebook")
        logger.info(f"Result: {result}")

    def test_unauthorized_user_cannot_access_workspaces(self, page_setup):
        """
        Scenario: Unauthorized user cannot access workspaces page
        Steps:
            1. Login with indexing_acct (indexing_account) user
            2. Navigate to workspaces page
            3. Verify user is unable to access workspaces page
        """
        workspaces_page = WorkspacesPage()
        login_page = LoginPage()
        logger.info("# Logging in with mainAcct")
        login_page.go_to(page_setup)
        # login with indexing_account user
        login_page.login(
            page_setup,
            user="indexing_account",
        )
        # navigates to workspaces(plural) page
        page_setup.goto(workspaces_page.BASE_URL)
        # Verify WorkspaceRequestAccess page is loaded
        page_setup.wait_for_load_state("load")
        screenshot(page_setup, "WorkspaceRequestAccess")
        current_url = page_setup.url
        assert (
            "WorkspaceRequestAccess" in current_url
        ), f"Current URL after logging in: {current_url}"
        # Verify unauthorized message is displayed on page
        screenshot(page_setup, "UnauthorizedMsg")
        unauthorized_msg = page_setup.locator(workspaces_page.UNAUTHORIZED_MSG)
        expect(unauthorized_msg).to_be_visible(timeout=5000)

    def test_verify_session_stays_active_during_active_use(self, page_setup):
        """
        Scenario: Verify workspace session stays active during active use
        Steps:
            1. Login with main_acct (main_account) user
            2. Navigate to workspaces page
            3. Launch a workspace and perform an activity for 15mins
            4. Validate the session stays active
        """
        return

    def test_launch_and_terminate_workspaces(self, page_setup):
        """
        Scenario: Launch and Terminate all workspaces
        Steps:
            1. Login with main_acct (main_account) user
            2. Navigate to workspaces page
            3. For each workspace launch and terminate the workspace
            4. Push results to SQS and send slack notificationœ
        """
        # Post slack message only if its a nightly-build run
        return
