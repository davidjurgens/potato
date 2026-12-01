"""EC.staleness_of treats ChromeDriver's detached-node error as stale.

No browser needed: the element is a stand-in that raises what ChromeDriver
158 raised during the nightly runs. tests/selenium/conftest.py patches it.
"""

import pytest
from selenium.common.exceptions import (StaleElementReferenceException,
                                        WebDriverException)
from selenium.webdriver.support import expected_conditions as EC


class _Element:
    def __init__(self, error=None):
        self.error = error

    def is_enabled(self):
        if self.error:
            raise self.error
        return True


@pytest.mark.parametrize("error, stale", [
    (None, False),
    (StaleElementReferenceException("stale element not found"), True),
    (WebDriverException('unknown error: unhandled inspector error: {"code":-32000,'
                        '"message":"Node with given id does not belong to the document"}'),
     True),
])
def test_a_detached_node_counts_as_stale(error, stale):
    assert EC.staleness_of(_Element(error))(None) is stale


def test_other_driver_errors_still_raise():
    with pytest.raises(WebDriverException):
        EC.staleness_of(_Element(WebDriverException("chrome not reachable")))(None)
