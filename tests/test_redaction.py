"""Tests for centralized secret redaction."""

from netorch.redaction import REDACTED, redact_data


def test_redact_nested_secrets_and_inline_tokens() -> None:
    payload = {
        "site": "campus-a",
        "client_secret": "super-secret-value",
        "headers": {
            "Authorization": "Bearer eyJhbGciOiJIUzI1NiJ9.abcdef123456",
            "Set-Cookie": "TPOMADA_SESSIONID=xyz987",
            "Content-Type": "application/json",
        },
        "nested": [
            {"wifi_psk": "my-wifi-pass", "ssid": "Guest"},
            "error connecting with password=hunter2 and Bearer abcd1234efgh",
        ],
    }

    scrubbed = redact_data(payload)
    assert scrubbed["site"] == "campus-a"
    assert scrubbed["client_secret"] == REDACTED
    assert scrubbed["headers"]["Authorization"] == REDACTED
    assert scrubbed["headers"]["Set-Cookie"] == REDACTED
    assert scrubbed["headers"]["Content-Type"] == "application/json"
    assert scrubbed["nested"][0]["wifi_psk"] == REDACTED
    assert scrubbed["nested"][0]["ssid"] == "Guest"
    assert "hunter2" not in scrubbed["nested"][1]
    assert "abcd1234efgh" not in scrubbed["nested"][1]
