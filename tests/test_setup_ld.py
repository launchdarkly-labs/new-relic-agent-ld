"""setup_ld.py must be safe to run twice. The LaunchDarkly API is faked in memory."""

import logging
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import setup_ld  # noqa: E402

from stage.ld_api import LDApi, LDApiError  # noqa: E402


class FakeLD(LDApi):
    def __init__(self) -> None:
        self.project = "proj"
        self.env = "production"
        self.kinds = [{"key": "user"}]
        self.flag = None
        self.metrics = {}
        self.calls = []

    def get_environment(self):
        return {"_id": "env-id"}

    def list_context_kinds(self):
        return list(self.kinds)

    def put_context_kind(self, key, name, description=""):
        self.calls.append(("put_context_kind", key))
        self.kinds.append({"key": key})
        return {}

    def get_flag(self, flag_key):
        if self.flag is None:
            raise LDApiError(404, {"message": "not found"}, "GET", "/flag")
        return self.flag

    def create_flag(self, body):
        self.calls.append(("create_flag", body["key"]))
        self.flag = {
            "variations": [
                {"_id": f"id-{v['value']}", "value": v["value"]} for v in body["variations"]
            ],
            "environments": {"production": {"on": False, "rules": []}},
        }
        return self.flag

    def patch_flag(self, flag_key, instructions, comment=""):
        self.calls.append(("patch_flag", tuple(i["kind"] for i in instructions)))
        cfg = self.flag["environments"]["production"]
        for ins in instructions:
            if ins["kind"] == "turnFlagOn":
                cfg["on"] = True
            if ins["kind"] == "addRule":
                cfg["rules"].append(
                    {"_id": "rule-1", "description": ins["description"], "variation": 0}
                )
        return self.flag

    def get_metric(self, key):
        return self.metrics.get(key)

    def create_metric(self, body):
        self.calls.append(("create_metric", body["key"]))
        self.metrics[body["key"]] = dict(body)
        return body

    def list_metrics(self, query=None, limit=50):
        return list(self.metrics.values())


@pytest.fixture
def run_setup():
    log = logging.getLogger("test.setup_ld")

    def run(ld):
        setup_ld.ensure_context_kinds(ld, log)
        flag = setup_ld.ensure_flag(ld, log)
        setup_ld.ensure_env_targeting(ld, flag, log)
        return setup_ld.check_metrics(ld, log)

    return run


def test_first_run_creates_everything(run_setup):
    ld = FakeLD()
    assert run_setup(ld) is True
    kinds = [c[0] for c in ld.calls]
    assert kinds.count("create_flag") == 1
    assert ("put_context_kind", "request") in ld.calls
    assert ("patch_flag", ("turnFlagOn", "addRule")) in ld.calls
    assert kinds.count("create_metric") == 3
    assert ld.flag["environments"]["production"]["on"] is True


def test_second_run_changes_nothing(run_setup):
    ld = FakeLD()
    run_setup(ld)
    ld.calls.clear()
    assert run_setup(ld) is True
    assert ld.calls == []


def test_rule_carries_the_kind_clause():
    ld = FakeLD()
    seen = {}
    original = ld.patch_flag

    def spy(flag_key, instructions, comment=""):
        seen["instructions"] = instructions
        return original(flag_key, instructions, comment)

    ld.patch_flag = spy
    log = logging.getLogger("test.setup_ld")
    flag = setup_ld.ensure_flag(ld, log)
    setup_ld.ensure_env_targeting(ld, flag, log)
    add = [i for i in seen["instructions"] if i["kind"] == "addRule"][0]
    assert add["clauses"] == [
        {"contextKind": "user", "attribute": "kind", "op": "in", "values": ["user"]}
    ]
    assert add["variationId"] == "id-v1"
