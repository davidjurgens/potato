"""The admin Configuration tab against a running server.

Saving used to change only what the dashboard showed. Strategies that need
a restart are now greyed out, a save reaches the item manager, and a refused
save shows the server's reason instead of "Failed to update configuration".
"""

import time

import pytest
from selenium import webdriver
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import Select, WebDriverWait

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import (
    cleanup_test_directory,
    create_test_config,
    create_test_data_file,
    create_test_directory,
)

SCHEMES = [{"name": "q", "description": "Q", "annotation_type": "radio", "labels": ["a", "b"]}]


@pytest.fixture(scope="module")
def server():
    d = create_test_directory("admin_config_live_ui")
    data = create_test_data_file(d, [{"id": f"i{n}", "text": f"Item {n}"} for n in range(4)])
    cfg = create_test_config(d, SCHEMES, data_files=[data], require_password=False,
                             additional_config={"assignment_strategy": "fixed_order"})
    srv = FlaskTestServer(config_file=cfg, debug=False)
    assert srv.start()
    yield srv
    srv.stop()
    cleanup_test_directory(d)


@pytest.fixture(scope="module")
def driver():
    opts = ChromeOptions()
    for arg in ("--headless=new", "--no-sandbox", "--disable-dev-shm-usage",
                "--window-size=1280,900"):
        opts.add_argument(arg)
    opts.set_capability("goog:loggingPrefs", {"browser": "ALL"})
    d = webdriver.Chrome(options=opts)
    yield d
    d.quit()


def _open_config(driver, server):
    driver.get(f"{server.base_url}/admin")
    try:
        WebDriverWait(driver, 3).until(EC.presence_of_element_located((By.CLASS_NAME, "admin-tabs")))
    except Exception:
        driver.find_element(By.ID, "apiKey").send_keys(server.admin_api_key)
        driver.find_element(By.CSS_SELECTOR, 'button[type="submit"]').click()
        WebDriverWait(driver, 10).until(EC.presence_of_element_located((By.CLASS_NAME, "admin-tabs")))
    driver.find_element(By.CSS_SELECTOR, '.admin-tab[data-tab="config"]').click()
    WebDriverWait(driver, 10).until(
        lambda d: d.find_element(By.ID, "assignmentStrategy").get_attribute("value") == "fixed_order"
        or d.execute_script(
            "return [...document.getElementById('assignmentStrategy').options].some(o => o.disabled)"))
    time.sleep(0.5)


def test_strategies_that_need_a_restart_are_greyed_out(driver, server):
    _open_config(driver, server)
    options = {o.get_attribute("value"): o.get_attribute("disabled")
               for o in driver.find_elements(By.CSS_SELECTOR, "#assignmentStrategy option")}
    assert options["random"] is None and options["fixed_order"] is None
    assert options["active_learning"] == "true" and options["llm_confidence"] == "true"


def test_saving_a_strategy_reaches_assignment(driver, server):
    from potato.item_state_management import AssignmentStrategy, get_item_state_manager
    _open_config(driver, server)
    Select(driver.find_element(By.ID, "assignmentStrategy")).select_by_value("least_annotated")
    driver.find_element(By.CSS_SELECTOR, "#configForm button[type='submit']").click()
    WebDriverWait(driver, 10).until(
        lambda d: get_item_state_manager().assignment_strategy == AssignmentStrategy.LEAST_ANNOTATED)


def test_a_refused_save_shows_the_servers_reason(driver, server):
    _open_config(driver, server)
    # A disabled option cannot be picked by hand; force it to see the message.
    driver.execute_script("""
        const s = document.getElementById('assignmentStrategy');
        [...s.options].forEach(o => o.disabled = false);
        s.value = 'active_learning';""")
    driver.find_element(By.CSS_SELECTOR, "#configForm button[type='submit']").click()
    WebDriverWait(driver, 10).until(lambda d: "restart" in d.find_element(By.TAG_NAME, "body").text)
    severe = [e for e in driver.get_log("browser")
              if e["level"] == "SEVERE" and "favicon" not in e["message"]
              and "409" not in e["message"]
              and "Error updating config" not in e["message"]]
    assert not severe, severe
