"""Routing provider migration and actionable failures; no live requests."""
from io import BytesIO
import json
from urllib.error import HTTPError
import pytest
from hk_taxi import multi_journey
from hk_taxi.map_services import ORS_DIRECTIONS_URL
from hk_taxi.unified import journey_text, empty_state

CFG = dict(max_routes_per_request=3, timeout_seconds=20)


def test_live_route_uses_current_endpoint_and_preserves_payload(tmp_path, monkeypatch):
    monkeypatch.setenv('ORS_API_KEY', 'offline-route-placeholder')
    client = multi_journey.MapClient(tmp_path, CFG)
    captured = []
    a = dict(id='a', name='A', coordinate=[114.17, 22.30])
    b = dict(id='b', name='B', coordinate=[114.18, 22.31])
    via = dict(id='via', name='Via', coordinate=[114.175, 22.305])
    def request(url, body=None, key=None):
        captured.append((url, body, key))
        return json.dumps({'features': [{'geometry': {'coordinates': [a['coordinate'], b['coordinate']]},
            'properties': {'summary': {'distance': 3000, 'duration': 500}}}]}).encode()
    monkeypatch.setattr(client, '_request', request)
    result = client.route(a, b, via=[via])
    url, body, key = captured[0]
    assert url == ORS_DIRECTIONS_URL
    assert url.startswith('https://api.heigit.org/openrouteservice/')
    assert body == {'coordinates': [a['coordinate'], via['coordinate'], b['coordinate']],
                    'extra_info': ['tollways'], 'options': {'avoid_features': ['ferries'], 'avoid_borders': 'all'}}
    assert client.ors_calls == 1 and key == 'offline-route-placeholder'
    assert result['distance_m'] == 3000 and result['review_flags'] == []


@pytest.mark.parametrize('status,keyword', [(401,'authentication'), (403,'permissions'), (404,'not found'),
                                         (410,'retired'), (429,'rate limit'), (503,'unavailable')])
def test_http_failure_is_actionable_sanitized_and_not_retried(tmp_path, monkeypatch, status, keyword):
    calls = []
    class Opener:
        def open(self, request, timeout):
            calls.append(request.full_url)
            raise HTTPError(request.full_url, status, 'failure', {}, BytesIO(b'private-provider-body'))
    monkeypatch.setattr(multi_journey, 'build_opener', lambda *a: Opener())
    with pytest.raises(multi_journey.MapError) as caught:
        multi_journey.MapClient(tmp_path, CFG)._request(ORS_DIRECTIONS_URL, {}, 'offline-route-placeholder')
    text = str(caught.value)
    assert f'ORS HTTP {status}' in text and keyword in text and 'no automatic retry' in text
    assert len(calls) == 1
    assert 'offline-route-placeholder' not in text and 'private-provider-body' not in text


@pytest.mark.parametrize('status,zh,en', [(401,'认证失败','authentication failed'),
    (403,'拒绝访问','denied access'), (404,'地址不可用','endpoint was not found'),
    (410,'接口已停用','endpoint has been retired'), (429,'限流','rate-limited')])
@pytest.mark.parametrize('language', ['zh-Hans', 'zh-Hant', 'en'])
def test_route_service_failure_does_not_request_more_precise_places(status, zh, en, language):
    from opencc import OpenCC
    result = [{'status':'tool_error', 'error':f'ORS HTTP {status}; no automatic retry.'}]
    text, refs = journey_text(empty_state(), result, '', language)
    assert (en if language == 'en' else zh) in (text if language == 'en' else OpenCC('t2s').convert(text))
    assert 'more specific' not in text and '补充更具体' not in text
    assert refs == [] and 'HK$' not in text
