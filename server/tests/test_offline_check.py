"""The offline check itself (tools/check_offline.py at the repository root)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parents[2] / "tools" / "check_offline.py"
spec = importlib.util.spec_from_file_location("check_offline", TOOL)
assert spec and spec.loader
check_offline = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_offline)


def problems(source: str) -> list[str]:
    return list(check_offline.check_source(source, "x.py"))


@pytest.mark.parametrize(
    "source",
    [
        "import requests",
        "import urllib.request",
        "from urllib.request import urlopen",
        "from http import client",
        "import httpx as h",
        "import aiohttp\ns = aiohttp.ClientSession()",
        "from aiohttp import ClientSession",
        "URL = 'https://api.weather.gov/points/47,-122'",
        "x = f'https://tile.openstreetmap.org/{z}/{x}/{y}.png'",
        "HOST = 'wss://example.com/socket'",
    ],
)
def test_flags_network_clients_and_external_urls(source: str) -> None:
    assert problems(source)


@pytest.mark.parametrize(
    "source",
    [
        '"""See https://github.com/flightaware/dump978 for details."""',
        "def f():\n    'Docs: https://example.com/x'\n",
        "import asyncio\nimport aiohttp.web",
        "URL = 'http://127.0.0.1:8978/v1/health'",
        "URL = 'http://localhost:8978/'",
        "url = f'http://{host}:{port}/v1/status'",
        "from homeassistant.helpers.aiohttp_client import async_get_clientsession",
        "URL = 'https://example.org/x'  # offline-ok: test of the waiver",
    ],
)
def test_allows_local_and_documentation(source: str) -> None:
    assert problems(source) == []


def test_runtime_code_is_clean() -> None:
    assert check_offline.main([]) == 0
