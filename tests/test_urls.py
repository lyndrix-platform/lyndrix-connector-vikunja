"""The admin-entered address: validated hard, because the server fetches it."""

import pytest

from app.logic.accounts import AccountError, check_url
from app.model.urls import UrlError, normalize_base_url

GOOD = [
    ("http://vikunja.example", "http://vikunja.example"),
    ("https://vikunja.example", "https://vikunja.example"),
    ("  https://vikunja.example/  ", "https://vikunja.example"),
    ("https://vikunja.example/prefix/", "https://vikunja.example/prefix"),
    ("http://127.0.0.1", "http://127.0.0.1"),
    ("http://[::1]", "http://[::1]"),
    ("HTTPS://VIKUNJA.EXAMPLE", "HTTPS://VIKUNJA.EXAMPLE"),
]

BAD = [
    None,
    "",
    "   ",
    5,
    ["https://vikunja.example"],
    "vikunja.example",
    "ftp://vikunja.example",
    "ws://vikunja.example",
    "wss://vikunja.example",
    "file:///etc/passwd",
    "javascript:alert(1)",
    "gopher://vikunja.example",
    "https://",
    "https:///path",
    "https://user@vikunja.example",
    "https://user:pass@vikunja.example",
    "https://:pass@vikunja.example",
    "https://vikunja.example@evil.example",
    "https://vikunja.example#frag",
    "https://vikunja.example/#",
    "https://vikunja.example/x#frag",
    "https://vikunja.example?x=1",
    "https://vikunja.example/?",
    "https://vikunja.example:99999",
    "https://vikunja.example:0",
    "https://vikunja.example:abc",
    "https://vikunja .example",
    "https://vikunja.example/\nHost: evil",
    "https://vikunja.example/\x00",
    "https://" + "a" * 2100 + ".example",
]


@pytest.mark.parametrize(("raw", "expected"), GOOD)
def test_good_urls(raw, expected):
    assert normalize_base_url(raw) == expected


@pytest.mark.parametrize("raw", BAD)
def test_bad_urls(raw):
    with pytest.raises(UrlError):
        normalize_base_url(raw)


def test_the_account_layer_reports_the_field():
    with pytest.raises(AccountError) as info:
        check_url("https://u:p@vikunja.example")
    assert info.value.field == "url" and info.value.code == "invalid_url" and "p@" not in info.value.message
    assert "credentials" in info.value.message


def test_length_cap():
    assert normalize_base_url("https://" + "a" * 200 + ".example")
    with pytest.raises(UrlError, match="longer"):
        normalize_base_url("https://" + "a" * 2100)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://vikunja.example/api/v1", "https://vikunja.example"),
        ("https://vikunja.example/api/v1/", "https://vikunja.example"),
        ("https://vikunja.example/tasks/api/v1", "https://vikunja.example/tasks"),
        ("https://vikunja.example/api", "https://vikunja.example/api"),
    ],
)
def test_a_trailing_api_path_is_cut_off(raw, expected):
    assert normalize_base_url(raw) == expected
