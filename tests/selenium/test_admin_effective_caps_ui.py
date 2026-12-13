"""The admin dashboard shows the caps assignment uses.

* With ``per_annotator_quota.default`` set, the Configuration tab's per-user
  field is never read by the server, so it is disabled with a note saying
  why, and a save of the other fields still works.
* The Instances tab measures completion against the item's own cap (from
  ``num_annotators_per_item``), not 100% after one annotation.
"""

import time

import pytest
import requests
from selenium import webdriver
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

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
    d = create_test_directory("admin_effective_caps_ui")
    data = create_test_data_file(d, [{"id": f"i{n}", "text": f"Item {n}"} for n in range(4)])
    cfg = create_test_config(d, SCHEMES, data_files=[data], require_password=False,
                             additional_config={"assignment_strategy": "fixed_order",
                                                "num_annotators_per_item": 3,
                                                "max_annotations_per_user": 5,
                                                "per_annotator_quota": {"default": 2}})
    srv = FlaskTestServer(config_file=cfg, debug=False)
    assert srv.start()
    s = requests.Session()
    s.post(f"{srv.base_url}/register", data={"email": "alice", "pass": "pw"})
    s.post(f"{srv.base_url}/auth", data={"email": "alice", "pass": "pw"})
    s.get(f"{srv.base_url}/annotate")
    r = s.post(f"{srv.base_url}/updateinstance",
               json={"instance_id": "i0", "annotations": {"q:::a": "true"}})
    assert r.status_code == 200, r.text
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


def _open_admin(driver, server):
    driver.get(f"{server.base_url}/admin")
    try:
        WebDriverWait(driver, 3).until(EC.presence_of_element_located((By.CLASS_NAME, "admin-tabs")))
    except Exception:
        driver.find_element(By.ID, "apiKey").send_keys(server.admin_api_key)
        driver.find_element(By.CSS_SELECTOR, 'button[type="submit"]').click()
        WebDriverWait(driver, 10).until(EC.presence_of_element_located((By.CLASS_NAME, "admin-tabs")))


def _open_config(driver, server):
    _open_admin(driver, server)
    driver.find_element(By.CSS_SELECTOR, '.admin-tab[data-tab="config"]').click()
    WebDriverWait(driver, 10).until(
        lambda d: d.find_element(By.ID, "maxAnnotationsPerUser").get_attribute("value") == "2")
    time.sleep(0.3)


def test_the_per_user_field_is_locked_with_a_reason(driver, server):
    _open_config(driver, server)
    field = driver.find_element(By.ID, "maxAnnotationsPerUser")
    box = driver.find_element(By.ID, "maxAnnotationsPerUserUnlimited")
    note = driver.find_element(By.ID, "maxAnnotationsPerUserLocked")
    assert not field.is_enabled()
    assert not box.is_enabled()
    assert note.is_displayed()
    assert "per_annotator_quota.default" in note.text
    assert field.get_attribute("aria-describedby") == "maxAnnotationsPerUserLocked"
    # The per-item field is not affected.
    assert driver.find_element(By.ID, "maxAnnotationsPerItem").is_enabled()


def test_saving_another_field_still_works(driver, server):
    from potato.item_state_management import get_item_state_manager
    _open_config(driver, server)
    item = driver.find_element(By.ID, "maxAnnotationsPerItem")
    item.clear()
    item.send_keys("4")
    driver.find_element(By.CSS_SELECTOR, "#configForm button[type='submit']").click()
    WebDriverWait(driver, 10).until(
        lambda d: get_item_state_manager().max_annotations_per_item == 4)
    severe = [e for e in driver.get_log("browser")
              if e["level"] == "SEVERE" and "favicon" not in e["message"]]
    assert not severe, severe
    # Restore for the next test.
    item = driver.find_element(By.ID, "maxAnnotationsPerItem")
    item.clear()
    item.send_keys("3")
    driver.find_element(By.CSS_SELECTOR, "#configForm button[type='submit']").click()
    WebDriverWait(driver, 10).until(
        lambda d: get_item_state_manager().max_annotations_per_item == 3)


def test_instances_tab_shows_completion_against_the_cap(driver, server):
    _open_admin(driver, server)
    driver.find_element(By.CSS_SELECTOR, '.admin-tab[data-tab="instances"]').click()

    def row_for_i0(d):
        for tr in d.find_elements(By.CSS_SELECTOR, "#instances tbody tr"):
            cells = tr.find_elements(By.TAG_NAME, "td")
            if cells and cells[0].text == "i0":
                return cells
        return False

    cells = WebDriverWait(driver, 10).until(row_for_i0)
    assert cells[3].text == "33.3%"
