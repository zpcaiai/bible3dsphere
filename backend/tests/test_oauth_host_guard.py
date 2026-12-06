"""Bounded E2 tests for the actual OAuth redirect-host parser."""
import urllib.parse

import pytest

import main


pytestmark = pytest.mark.no_db


@pytest.mark.parametrize("value,expected", [
    ("https://HOLINESS.UK/path", "holiness.uk"),
    ("holiness.uk/path", "holiness.uk"),
    ("localhost:3000", "localhost"),
    ("", ""),
    (None, ""),
    ("https://[broken", ""),
    ("https://EXAMPLE.COM:443/", "example.com"),
    ("  example.com/path  ", "example.com"),
])
def test_host_parser_preserves_valid_and_malformed_input_contract(value, expected):
    assert main._extract_host(value) == expected


def test_host_parser_propagates_unexpected_dependency_failure(monkeypatch):
    def unavailable_parser(value):
        raise RuntimeError("owned unexpected URL parser failure")

    monkeypatch.setattr(urllib.parse, "urlparse", unavailable_parser)
    with pytest.raises(RuntimeError, match="owned unexpected URL parser failure"):
        main._extract_host("https://example.com/path")
