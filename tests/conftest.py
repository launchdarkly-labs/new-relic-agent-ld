import os

import pytest

# Keep the agent and the SDK offline in unit tests.
os.environ.setdefault("NEW_RELIC_MONITOR_MODE", "false")
os.environ.setdefault("NEW_RELIC_DEVELOPER_MODE", "true")  # instrument without a collector
os.environ.setdefault("NEW_RELIC_LOG", "stderr")
os.environ.setdefault("NEW_RELIC_LOG_LEVEL", "error")
os.environ.setdefault("NEW_RELIC_LAUNCH_DARKLY_ENABLED", "true")
os.environ.setdefault("NEW_RELIC_OPENTELEMETRY_ENABLED", "true")
os.environ.setdefault("LD_SDK_KEY", "sdk-test")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:1/0")  # unreachable on purpose


@pytest.fixture(scope="session")
def shop_app():
    import newrelic.agent

    newrelic.agent.initialize()
    import ldclient
    from ldclient.config import Config
    from ldclient.integrations.test_data import TestData

    td = TestData.data_source()
    td.update(td.flag("checkout-engine").variations("v1", "v2").variation_for_all(0))
    # Pre-set the SDK config so shop.app's init_ld_client() reuses it.
    import shop.ldsetup as ldsetup

    def fake_init():
        config = Config("sdk-test", update_processor_class=td, send_events=False)
        ldsetup.assert_agent_hook(config, required=True)
        ldclient.set_config(config)
        return ldclient.get()

    ldsetup.init_ld_client = fake_init
    from shop import app as shop_module

    shop_module.app.config["TESTING"] = True
    shop_module.app.config["PROPAGATE_EXCEPTIONS"] = False  # let Flask return 500 like gunicorn
    return shop_module, td
