from unittest.mock import Mock, call

import pytest
import requests

from backend.common import http


def response(status, retry_after=None):
    result = requests.Response()
    result.status_code = status
    result.url = "https://example.test/"
    result._content = b"{}"
    result._content_consumed = True
    if retry_after is not None:
        result.headers["Retry-After"] = retry_after
    return result


def test_reuses_session_with_headers_and_retry_after(monkeypatch):
    session = Mock(spec=requests.Session)
    session.get.side_effect = [response(429, "4"), response(200)]
    sleep = Mock()
    monkeypatch.setattr(http, "time", Mock(sleep=sleep))
    result = http.get(
        "https://example.test/",
        session=session,
        headers={"user-agent": "test"},
        max_retry_after=5,
    )
    assert result.status_code == 200
    assert session.get.call_count == 2
    assert session.get.call_args.kwargs["headers"]["User-Agent"] == "test"
    assert sleep.call_args_list == [call(4)]


@pytest.mark.parametrize(
    "options", [{"max_retry_after": 5}, {"retry_rate_limited": False}]
)
def test_rate_limit_surfaces_original_response(monkeypatch, options):
    session = Mock(spec=requests.Session)
    limited = response(429, "120")
    session.get.return_value = limited
    sleep = Mock()
    monkeypatch.setattr(http, "time", Mock(sleep=sleep))
    with pytest.raises(requests.HTTPError) as error:
        http.get("https://example.test/", session=session, **options)
    assert error.value.response is limited
    assert session.get.call_count == 1
    sleep.assert_not_called()


def test_follows_a_short_retry_after_by_default(monkeypatch):
    session = Mock(spec=requests.Session)
    session.get.side_effect = [response(429, "30"), response(200)]
    sleep = Mock()
    monkeypatch.setattr(http, "time", Mock(sleep=sleep))
    assert http.get("https://example.test/", session=session).status_code == 200
    assert sleep.call_args_list == [call(30)]


def test_post_sends_body_and_does_not_retry_by_default():
    session = Mock(spec=requests.Session)
    session.request.return_value = response(503)
    with pytest.raises(requests.HTTPError):
        http.request("POST", "https://example.test/", session=session, json={"a": 1})
    session.request.assert_called_once()
    assert session.request.call_args.args[0] == "POST"
    assert session.request.call_args.kwargs["json"] == {"a": 1}


def test_invalid_request_is_not_retried():
    session = Mock(spec=requests.Session)
    session.get.side_effect = requests.exceptions.InvalidURL("invalid")
    with pytest.raises(requests.exceptions.InvalidURL):
        http.get("https://example.test/", session=session)
    session.get.assert_called_once()


@pytest.mark.parametrize(
    "url, agent",
    [
        ("https://api.eia.gov/v2/x", requests.utils.default_user_agent()),
        ("https://oui.doleta.gov/x", requests.utils.default_user_agent()),
        ("https://api.census.gov/x", http.UA),
        ("https://eia.gov.example.test/x", http.UA),
    ],
)
def test_client_identifier_by_publisher(url, agent):
    session = Mock(spec=requests.Session)
    session.get.return_value = response(200)
    http.get(url, session=session)
    assert session.get.call_args.kwargs["headers"]["User-Agent"] == agent


def test_explicit_client_identifier_is_kept():
    session = Mock(spec=requests.Session)
    session.get.return_value = response(200)
    http.get("https://www.eia.gov/", session=session, user_agent="named/1.0")
    assert session.get.call_args.kwargs["headers"]["User-Agent"] == "named/1.0"
