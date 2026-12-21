# Login Page
import os
import re
import time

import pytest
from pages.user_register import UserRegister
from playwright.sync_api import Page
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import expect
from utils import logger
from utils.gen3_admin_tasks import get_portal_config
from utils.misc import retry
from utils.test_execution import screenshot


class LoginPage(object):
    def __init__(self):
        if pytest.frontend_url:
            self.BASE_URL = f"{pytest.root_url_portal}/Login"
        else:
            self.BASE_URL = f"{pytest.root_url_portal}/login"
        # Locators
        self.LOGIN_BUTTONS = [
            "//button[contains(normalize-space(), 'Dev login')]",
            "//button[contains(normalize-space(), 'Google')]",
            "//button[contains(normalize-space(), 'BioData Catalyst Developer Login')]",
        ]
        self.READY_CUE = "//button[contains(normalize-space(), 'ORCID Login')]"
        self.GEN3_RAS_LOGIN_BUTTON = (
            "//button[contains(normalize-space(), 'Login from RAS')]"
        )
        self.GEN3_ORCID_LOGIN_BUTTON = (
            "//button[contains(normalize-space(), 'ORCID Login')]"
        )
        self.LOGOUT_LOCATOR = re.compile("Logout", re.IGNORECASE)
        self.POP_UP_BOX = "//section[contains(@class, 'mantine-Modal-content')] | //div[@class='popup__box']"  # pop_up_box
        self.POP_UP_ACCEPT_BUTTON = (
            "xpath=.//button[contains(normalize-space(),'Accept')]"
        )
        self.RAS_SIGN_IN_BUTTON = "//button[contains(text(),'Sign in')]"
        self.RAS_USERNAME_INPUT = "//input[@id='USER']"
        self.RAS_PASSWORD_INPUT = "//input[@id='PASSWORD']"
        self.RAS_GRANT_BUTTON = "//input[@value='Grant']"
        self.RAS_AUTHORIZATION_BOX = "//div[@class='auth-list']"
        self.RAS_ACCEPT_AUTHORIZATION_BUTTON = (
            "//button[contains(text(), 'I authorize.')]"
        )
        self.RAS_DENY_AUTHORIZATION_BUTTON = "//button[contains(text(), 'Cancel')]"
        self.ORCID_REJECT_COOKIE_BUTTON = "//button[@id='onetrust-reject-all-handler']"
        self.ORCID_USERNAME_INPUT = "//input[@id='username-input']"
        self.ORCID_PASSWORD_INPUT = "//input[@id='password']"
        self.ORCID_LOGIN_BUTTON = "//button[@id='signin-button']"
        self.REGISTER_BUTTON = "//button[contains(text(),'Register')]"
        # from the list below, the LOGIN_BUTTON is selected in order of preference
        # if it doesnt find DEV_LOGIN button, it looks for GOOGLE LOGIN button instead and so on
        self.USER_PROFILE_DROPDOWN = (
            "//i[@class='g3-icon g3-icon--user-circle top-icon-button__icon']"
        )

    # TODO: see how to remove this parameter capture_screenshot
    def go_to(self, page: Page, url=None, capture_screenshot=True):
        """Goes to the login page"""
        if url:
            page.goto(url)
        else:
            page.goto(self.BASE_URL)
            page.wait_for_selector(self.READY_CUE, state="visible")
        if capture_screenshot:
            screenshot(page, "LoginPage")

    def login(
        self,
        page: Page,
        user="main_account",
        idp="Google",
        validate_username_locator=True,
        capture_screenshot=True,
        skip_user_registeration=False,
    ):
        """
        Sets up Dev Cookie for main Account and logs in with Google
        Also checks if the access_token exists after login
        """
        page.context.add_cookies(
            [
                {
                    "name": "dev_login",
                    "value": pytest.users[user],
                    "url": pytest.root_url_portal,
                }
            ]
        )
        # printing cookies if needed for debugging purposes
        expect(page.locator(self.GEN3_RAS_LOGIN_BUTTON)).to_be_visible(timeout=30000)
        self.handle_popup(page)
        if idp == "ORCID":
            self.orcid_login(page)
            logged_in_user = os.environ["CI_TEST_ORCID_USERID"]
        elif idp == "RAS":
            self.ras_login(page)
            logged_in_user = os.environ["CI_TEST_RAS_EMAIL"].split("@")[0]
        else:
            logger.info(self.LOGIN_BUTTONS)
            for login_button in self.LOGIN_BUTTONS:
                logger.info(login_button)
                try:
                    button = page.locator(login_button)
                    if button.is_enabled(timeout=5000):
                        button.click()
                        logger.info(f"Clicked on login button : {login_button}")
                        break
                except Exception:
                    logger.info(f"Login Button {login_button} not found or not enabled")
                logged_in_user = pytest.users[user]
        if capture_screenshot:
            screenshot(page, "AfterLogin")
        page.wait_for_load_state("load")
        # TODO: Remove the below check once GFF team resolves the issue
        if validate_username_locator:
            page.wait_for_url(lambda url: "login" not in url.lower())
        current_url = page.url
        logger.info(f"Current URL after logging in: {current_url}")
        if "/user/register" in current_url:
            logger.info(f"Registering User {pytest.users[user]}")
            if skip_user_registeration:
                logger.info("Skipping user registration")
                return
            user_register = UserRegister()
            user_register.register_user(page, user_email=pytest.users[user])
        self.handle_popup(page)
        if validate_username_locator:
            self.validate_username(page, logged_in_user)
        screenshot(page, "AfterLogin")
        access_token_cookie = next(
            (
                cookie
                for cookie in page.context.cookies()
                if cookie["name"] == "access_token"
            ),
            None,
        )
        if validate_username_locator:
            assert (
                access_token_cookie is not None
            ), "Access token cookie not found after login"
        return access_token_cookie

    def validate_username(self, page, logged_in_user):
        screenshot(page, "BeforeUsernameValidation")
        res = get_portal_config(json_file_name="navigation")

        if res.get("components", {}).get("topBar", {}).get("useProfileDropdown", ""):
            self.handle_popup(page)
            page.locator(self.USER_PROFILE_DROPDOWN).click()
            username = page.locator("//div[@class='ant-popover-title']").filter(
                has_text=re.compile(logged_in_user, re.IGNORECASE)
            )
        else:
            username = page.locator("a, p, span").get_by_text(logged_in_user)

        expect(username).to_be_visible(timeout=120000)

    def orcid_login(self, page: Page):
        # Click on 'ORCID Login' on Gen3 Login Page
        gen3_orcid_login_button = page.locator(self.GEN3_ORCID_LOGIN_BUTTON)
        expect(gen3_orcid_login_button).to_be_visible(timeout=5000)
        gen3_orcid_login_button.click()
        time.sleep(10)
        page.wait_for_url("**orcid.org/**")
        screenshot(page, "AfterGen3ORCIDLoginButtonClick")
        # Perform ORCID Login
        orcid_login_button = page.locator(self.ORCID_LOGIN_BUTTON)
        expect(orcid_login_button).to_be_visible(timeout=5000)
        page.locator(self.ORCID_USERNAME_INPUT).fill(os.environ["CI_TEST_ORCID_USERID"])
        page.locator(self.ORCID_PASSWORD_INPUT).fill(
            os.environ["CI_TEST_ORCID_PASSWORD"]
        )
        # Additional Check for ORCID Login Page
        page.wait_for_load_state("load")
        current_url = page.url
        if "/user/register" in current_url:
            logger.info("Registering User for ORCID")
            user_register = UserRegister()
            user_register.register_user(page, user_email="orcid@example.org")
        # Handle the Cookie Settings Pop-Up
        if page.locator(self.ORCID_REJECT_COOKIE_BUTTON).is_visible():
            page.locator(self.ORCID_REJECT_COOKIE_BUTTON).click()
            page.locator(self.ORCID_REJECT_COOKIE_BUTTON).wait_for(state="hidden")
        screenshot(page, "BeforeORCIDLogin")
        orcid_login_button.click()
        screenshot(page, "AfterORCIDLoginButtonClick")
        page.wait_for_url(f"https://{pytest.hostname}/**", timeout=300000)

    def ras_login(
        self,
        page: Page,
        username="",
        password="",
        email="",
        portal_test=True,
    ):
        username = username or os.environ["CI_TEST_RAS_EMAIL"].split("@")[0]
        password = password or os.environ["CI_TEST_RAS_PASSWORD"]
        email = email or os.environ["CI_TEST_RAS_EMAIL"]
        if portal_test is True:
            # Click on 'Login from RAS' on Gen3 Login Page
            page.locator(self.GEN3_RAS_LOGIN_BUTTON).click()
            # Perform RAS Login
            self.ras_login_form(page, username, password)
            screenshot(page, "RASAfterClickingGrantButton")
        else:
            self.ras_login_form(page, username, password)
        page.wait_for_load_state("load")
        current_url = page.url
        if "/user/register" in current_url:
            logger.info(f"Registering User {email}")
            user_register = UserRegister()
            user_register.register_user(page, user_email=email)
            page.wait_for_load_state("load")

    def ras_login_form(self, page: Page, username: str, password: str):
        screenshot(page, "RASLoginPage")
        page.locator(self.RAS_USERNAME_INPUT).fill(username)
        page.locator(self.RAS_PASSWORD_INPUT).fill(password)
        ras_signin_button = page.locator(self.RAS_SIGN_IN_BUTTON)
        ras_signin_button.click()
        screenshot(page, "RASAfterLogging")
        page.wait_for_load_state("load")
        time.sleep(10)
        # Handle "Yes, I authorize." button
        authorize_button = page.locator(self.RAS_ACCEPT_AUTHORIZATION_BUTTON)
        if authorize_button.count() > 0:
            expect(authorize_button).to_be_enabled()
            logger.info("Clicking on authorization button")
            authorize_button.click()
            page.wait_for_load_state("load")
        # Handle the Grant access button
        if page.locator(self.RAS_GRANT_BUTTON).is_visible():
            logger.info("Clicking on Grant button")
            page.locator(self.RAS_GRANT_BUTTON).click()

    def logout(self, page: Page, capture_screenshot=True):
        """Logs out and wait for Login button on nav bar"""
        res = get_portal_config(json_file_name="navigation")
        self.handle_popup(page)
        # Check if useProfileDropdown is set to True and perform logout accordingly
        if res.get("components", {}).get("topBar", {}).get("useProfileDropdown", ""):
            page.locator(self.USER_PROFILE_DROPDOWN).click()
            screenshot(page, "BeforeLogout")
            page.get_by_text(self.LOGOUT_LOCATOR).click(timeout=10000)
        # Click on Logout button to logout
        else:
            page.locator("a, p, span").get_by_text("Logout").click(timeout=60000)
            logger.info("Clicked on logout button")
        nav_bar_login_button = page.get_by_text("Login", exact=True)
        # commons-frontend-app may have a pop up after clicking logout
        self.handle_popup(page)
        if capture_screenshot:
            screenshot(page, "AfterLogout")
        expect(nav_bar_login_button).to_be_visible(timeout=10000)

    # function to handle pop ups after login
    def handle_popup(self, page: Page):
        """Handling UA popups during login and logout."""

        page.wait_for_load_state("load")

        popup_locator = page.locator(self.POP_UP_BOX).first

        try:
            popup_locator.wait_for(state="visible", timeout=5000)
            is_popup_visible = True
        except PlaywrightTimeoutError:
            is_popup_visible = False

        if is_popup_visible:
            logger.info("Popup message found")
            logger.info(f"Popup content: {popup_locator.inner_text()}")
            popup_locator.evaluate("""
                                   element => {
                                       if (element && element.scrollHeight > element.clientHeight) {
                                           element.scrollTop = element.scrollHeight;
                                       }
                                   }
                                   """)
            screenshot(page, "DataUsePopup")
            accept_button = popup_locator.locator(self.POP_UP_ACCEPT_BUTTON).first
            if accept_button.is_visible():
                logger.info("Clicking on Accept button")
                accept_button.click()
                # Wait until the popup is completely dismissed
                popup_locator.wait_for(state="hidden", timeout=30000)
                logger.info("Popup dismissed successfully")
                screenshot(page, "AfterPopUpAccept")
            else:
                logger.warning("Popup found but Accept button is not visible")
        else:
            logger.info("Popup message not found")
