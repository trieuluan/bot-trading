import time

from backend.app import exness_execution as ee
from backend.app.exness_demo_client import ExnessDemoClient
from backend.tests.test_exness_execution import dummy_api, setup_env  # noqa: F401
from bot import runner_worker


def test_can_modify_valid_on_fresh_client_after_prepare():
    api = dummy_api()
    assert ExnessDemoClient(api).can_modify is False
    ExnessDemoClient(api).prepare("XAUUSD", require_flat=False)
    assert ExnessDemoClient(api).can_modify is True


def test_c6_passed_requires_recent_demo_stop_management():
    now = int(time.time())
    api = dummy_api()
    assert runner_worker.c6_passed(api.account_id, now=now) is False
    ee.verify_and_sync_account(api, now=now)
    assert runner_worker.c6_passed(api.account_id, now=now) is True
    assert runner_worker.c6_passed(api.account_id, now=now + 600) is False
