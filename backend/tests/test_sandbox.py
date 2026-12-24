"""Sandbox runner tests: Docker isolation (network/memory/timeout) + local fallback."""
from __future__ import annotations

import time

import pytest

from app.core.config import get_settings
from app.sandbox.docker_runner import DockerSandboxRunner, SANDBOX_IMAGE
from app.sandbox.local_runner import LocalSandboxRunner


@pytest.fixture
def docker_runner():
    if not DockerSandboxRunner.is_available(SANDBOX_IMAGE):
        pytest.skip(f"Docker 或镜像 {SANDBOX_IMAGE} 不可用")
    return DockerSandboxRunner()


@pytest.mark.asyncio
async def test_docker_sandbox_pytest_pass_and_parse(docker_runner):
    files = {
        "solution.py": "def add(a, b):\n    return a + b\n",
        "test_sol.py": "from solution import add\n\ndef test_add():\n    assert add(2, 3) == 5\n\ndef test_neg():\n    assert add(-1, 1) == 0\n",
    }
    res = await docker_runner.run(files, timeout_sec=30)
    assert res.mode == "docker"
    assert res.exit_code == 0
    assert res.pytest_passed
    assert res.total == 2 and res.passed_count == 2
    assert res.pass_rate == 1.0
    assert res.collection_error is False


@pytest.mark.asyncio
async def test_docker_sandbox_network_isolated(docker_runner):
    """--network none must block external network connections inside sandbox."""
    code = (
        "import socket\n"
        "def net_reachable():\n"
        "    try:\n"
        "        socket.create_connection(('8.8.8.8', 53), timeout=2)\n"
        "        return True\n"
        "    except OSError:\n"
        "        return False\n"
    )
    test = (
        "from solution import net_reachable\n"
        "def test_offline():\n"
        "    assert net_reachable() is False\n"
    )
    res = await docker_runner.run({"solution.py": code}, test_case=test, timeout_sec=20)
    assert res.pytest_passed, res.error_brief


@pytest.mark.asyncio
async def test_docker_sandbox_timeout_kills_infinite_loop(docker_runner):
    code = "def spin():\n    while True:\n        pass\n"
    test = "from solution import spin\n\ndef test_spin():\n    spin()\n"
    t0 = time.perf_counter()
    res = await docker_runner.run({"solution.py": code}, test_case=test, timeout_sec=3.0)
    elapsed = time.perf_counter() - t0
    assert res.timed_out is True
    assert res.pytest_passed is False
    assert res.pass_rate == 0.0
    assert elapsed < 15.0


@pytest.mark.asyncio
async def test_local_runner_fallback_pass_and_collection_error(tmp_path):
    runner = LocalSandboxRunner(scratch_root=tmp_path)
    ok = await runner.run({"solution.py": "x = 1\n"}, test_case="from solution import x\n\ndef test_x():\n    assert x == 1\n")
    assert ok.exit_code == 0 and ok.pytest_passed

    bad = await runner.run({"solution.py": "x = 1\n"}, test_case="from nonexistent_module_xyz import foo\n")
    assert bad.pytest_passed is False
    assert bad.collection_error is True
    assert bad.pass_rate == 0.0
