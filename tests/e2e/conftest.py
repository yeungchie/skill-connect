import secrets
from types import SimpleNamespace

import pytest

from .support import E2EConfig, Harness, load_config


def pytest_collection_modifyitems(config, items):
    if config.getoption("--run-e2e"):
        return
    skip = pytest.mark.skip(
        reason="real e2e tests require --run-e2e and a configured external environment"
    )
    for item in items:
        if "e2e" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(scope="session")
def _e2e_config_base(request) -> E2EConfig:
    if not request.config.getoption("--run-e2e"):
        pytest.skip("real e2e tests require --run-e2e")
    try:
        return load_config()
    except Exception as exc:
        pytest.fail(str(exc), pytrace=False)


@pytest.fixture(scope="session")
def e2e_harness(_e2e_config_base: E2EConfig) -> Harness:
    harness = Harness.create(_e2e_config_base)
    try:
        yield harness
    finally:
        harness.close()


@pytest.fixture(scope="session")
def e2e_config(e2e_harness: Harness) -> E2EConfig:
    return e2e_harness.config


@pytest.fixture(scope="session")
def primary_agent(e2e_harness: Harness, e2e_config: E2EConfig):
    code = "E2P" + secrets.token_hex(3).upper()
    label = "e2e-primary-" + code.lower()
    process = e2e_harness.start_agent(code, label)
    client = e2e_config.make_client(
        runtime=e2e_harness.runtime,
        log_dir=e2e_harness.logs,
    )
    try:
        session = e2e_harness.wait_for_session(client, process)
    finally:
        client.close()
    try:
        yield SimpleNamespace(
            code=session.code,
            label=label,
            process=process,
        )
    finally:
        e2e_harness.terminate(process)


@pytest.fixture()
def remote_client(e2e_harness: Harness, e2e_config: E2EConfig):
    client = e2e_config.make_client(
        runtime=e2e_harness.runtime,
        log_dir=e2e_harness.logs,
    )
    try:
        yield client
    finally:
        client.close()
