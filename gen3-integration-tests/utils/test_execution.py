import allure
from allure_commons.types import AttachmentType
from utils.misc import logger, retry


def screenshot(page, file_name):
    try:
        allure.attach(
            page.screenshot(timeout=10000),
            name=file_name,
            attachment_type=AttachmentType.PNG,
        )
    except Exception as e:
        logger.warning(f"Screenshot '{file_name}' failed: {e}")


@retry(6, 10, exceptions=(AssertionError))
def assert_with_retry(operation, expected, actual, error_prefix):
    if operation == "equals":
        assert (
            expected == actual
        ), f"{error_prefix}: expected - {expected}, actual - {actual}"
    else:
        raise Exception(f"Unsupported 'assert_with_retry' operation: {operation}")
