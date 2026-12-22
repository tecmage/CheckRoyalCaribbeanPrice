"""fetch_profile_bookings(): the Akamai-gated bookings endpoint (jdeath #153).

Fallback user-agents, telling an Akamai block from an ordinary failure, the
plain-route booking count in the blocked message, and the config override.
"""
from unittest.mock import MagicMock

import pytest

import CheckRoyalCaribbeanPrice as crccl

ANDROID, IOS = crccl.PROFILE_BOOKINGS_USER_AGENTS[0], crccl.PROFILE_BOOKINGS_USER_AGENTS[1]


@pytest.fixture(autouse=True)
def restore_user_agents():
    saved = list(crccl.PROFILE_BOOKINGS_USER_AGENTS)
    yield
    crccl.PROFILE_BOOKINGS_USER_AGENTS[:] = saved


def _response(status, server="istio-envoy", text="", payload=None):
    resp = MagicMock()
    resp.status_code = status
    resp.headers = {"server": server}
    resp.text = text
    resp.json.return_value = payload
    return resp


AKAMAI_403 = _response(403, "AkamaiGHost", "<HTML><H1>Access Denied</H1></HTML>")


def _account(session_responses):
    """Account whose session answers the direct (non-engine) requests in order."""
    account = crccl.AccountInfo(username="user@example.com", password="pw")
    session = MagicMock()
    session.request.side_effect = session_responses
    account.access = MagicMock(token="tok", id="acct1", session=session)
    return account, session


def _engine(monkeypatch, results):
    """Stub the request engine; record the user-agent of each call."""
    seen = []
    results = list(results)

    def fake(account_info, method, url, params=None, headers=None, **_):
        seen.append((url, headers["user-agent"], params))
        return results.pop(0)

    monkeypatch.setattr(crccl, "_execute_api_request", fake)
    return seen


def _logs(monkeypatch):
    lines = []
    monkeypatch.setattr(crccl, "log", lambda msg="", *a, **k: lines.append(str(msg)))
    return lines


def test_first_user_agent_works_no_extra_requests(monkeypatch):
    ok = _response(200)
    seen = _engine(monkeypatch, [ok])
    account, session = _account([])
    assert crccl.fetch_profile_bookings(account) is ok
    assert [ua for _, ua, _ in seen] == [ANDROID]
    assert seen[0][0].endswith("/v1/profileBookings/enriched/acct1")
    assert seen[0][2] == {"brand": "R", "includeCheckin": "true"}
    session.request.assert_not_called()


def test_celebrity_brand_and_checkin_flag(monkeypatch):
    seen = _engine(monkeypatch, [_response(200)])
    account, _ = _account([])
    account.cruise_line = "celebritycruises"
    crccl.fetch_profile_bookings(account, include_checkin=False)
    assert seen[0][2] == {"brand": "C", "includeCheckin": "false"}


def test_akamai_block_falls_back_to_next_user_agent_and_remembers_it(monkeypatch):
    ok = _response(200)
    seen = _engine(monkeypatch, [None, ok])
    account, session = _account([AKAMAI_403])
    lines = _logs(monkeypatch)
    assert crccl.fetch_profile_bookings(account) is ok
    assert [ua for _, ua, _ in seen] == [ANDROID, IOS]
    assert session.request.call_count == 1          # just the classification re-ask
    assert crccl.PROFILE_BOOKINGS_USER_AGENTS[0] == IOS   # winner goes first next time
    assert not lines                                 # a recovered block is silent


@pytest.mark.parametrize("probe", [
    _response(500),                                  # server error
    _response(401, text='{"error":"token"}'),        # expired token
    _response(403, text='{"errors":[{"errorCode":"X"}]}'),  # the API's own 403, not Akamai
    None,                                            # network error on the re-ask
])
def test_ordinary_failure_does_not_burn_the_fallbacks(monkeypatch, probe):
    seen = _engine(monkeypatch, [None])
    account, session = _account([probe] if probe is not None else [ConnectionError("down")])
    lines = _logs(monkeypatch)
    assert crccl.fetch_profile_bookings(account) is None
    assert len(seen) == 1                            # second user-agent never tried
    assert not lines                                 # caller reports the generic failure


def test_all_blocked_reports_block_and_withheld_booking_count(monkeypatch):
    seen = _engine(monkeypatch, [None, None])
    plain = _response(200, payload={"payload": {"profileBookings": [{}, {}, {}]}})
    account, session = _account([AKAMAI_403, AKAMAI_403, plain])
    lines = _logs(monkeypatch)
    assert crccl.fetch_profile_bookings(account) is None
    assert len(seen) == 2
    text = "\n".join(lines)
    assert "Akamai" in text and "403" in text
    assert "3 booking(s)" in text
    assert "bookingsUserAgent" in text
    # the count comes from the bare (non-enriched) list, asked with web identity
    plain_call = session.request.call_args_list[-1].kwargs
    assert plain_call["url"].endswith("/v1/profileBookings/acct1")
    assert plain_call["headers"]["AppKey"] == crccl.APPKEY_WEB
    assert "user-agent" not in plain_call["headers"]


def test_all_blocked_still_reports_when_plain_route_fails_too(monkeypatch):
    _engine(monkeypatch, [None, None])
    account, _ = _account([AKAMAI_403, AKAMAI_403, AKAMAI_403])
    lines = _logs(monkeypatch)
    assert crccl.fetch_profile_bookings(account) is None
    text = "\n".join(lines)
    assert "Akamai" in text and "booking(s) on file" not in text


def test_single_shot_sends_auth_and_app_identity(monkeypatch):
    _engine(monkeypatch, [None])
    account, session = _account([_response(500)])
    crccl.fetch_profile_bookings(account)
    headers = session.request.call_args.kwargs["headers"]
    assert headers["Access-Token"] == "tok" and headers["vds-id"] == "acct1"
    assert headers["user-agent"] == ANDROID
    assert headers["appkey"] == crccl.PROFILE_BOOKINGS_HEADERS["appkey"]
    assert "AppKey" not in headers                   # no second, conflicting key


def test_config_user_agent_is_tried_first_builtins_kept(monkeypatch):
    crccl.set_bookings_user_agent("  custom/9 (app) okhttp/5  ")
    assert crccl.PROFILE_BOOKINGS_USER_AGENTS == ["custom/9 (app) okhttp/5", ANDROID, IOS]
    seen = _engine(monkeypatch, [_response(200)])
    account, _ = _account([])
    crccl.fetch_profile_bookings(account)
    assert seen[0][1] == "custom/9 (app) okhttp/5"


@pytest.mark.parametrize("value", [None, "", "   "])
def test_blank_config_user_agent_changes_nothing(value):
    crccl.set_bookings_user_agent(value)
    assert crccl.PROFILE_BOOKINGS_USER_AGENTS == [ANDROID, IOS]


def test_config_user_agent_equal_to_a_builtin_is_not_duplicated():
    crccl.set_bookings_user_agent(IOS)
    assert crccl.PROFILE_BOOKINGS_USER_AGENTS == [IOS, ANDROID]


def test_is_akamai_block_survives_garbage():
    assert crccl._is_akamai_block(None) is False
    assert crccl._is_akamai_block(_response(200, "AkamaiGHost")) is False
    assert crccl._is_akamai_block(AKAMAI_403) is True
    assert crccl._is_akamai_block(_response(403, "", "Access Denied")) is True
