import httpx
import pytest

from app.historical_costs import exness_cost_observation, mexc_funding_history


def test_mexc_pages_and_time_bounds():
    calls = []
    def handler(request):
        page = int(request.url.params['page_num'])
        calls.append(page)
        return httpx.Response(200, json={'success': True, 'data': {'currentPage': page, 'totalPage': 2, 'resultList': [
            {'symbol': 'BTC_USDT', 'settleTime': 200 if page == 1 else 100, 'fundingRate': '0.001'}]}})
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = mexc_funding_history('BTC_USDT', 100, 200, client=client)
    assert calls == [1, 2]
    assert result['records'] == [{'settle_time_ms': 100, 'funding_rate': '0.001'}]
    assert result['status'] == 'available' and result['coverage'] == 'unverified'


def test_mexc_failure_and_conflict_unavailable():
    def handler(request):
        page = int(request.url.params['page_num'])
        return httpx.Response(200, json={'success': True, 'data': {'currentPage': page, 'totalPage': 2, 'resultList': [
            {'symbol': 'BTC_USDT', 'settleTime': 100, 'fundingRate': str(page)}]}})
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert mexc_funding_history('BTC_USDT', 0, 300, client=client)['status'] == 'unavailable'
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(503))) as client:
        assert mexc_funding_history('BTC_USDT', 0, 300, client=client)['records'] == []
    with pytest.raises(ValueError):
        mexc_funding_history('../BTC', 0, 300)


def test_mexc_rejects_shifted_pagination():
    for duplicate in (False, True):
        def handler(request):
            page = int(request.url.params['page_num'])
            total = 2 if duplicate or page == 1 else 3
            timestamp = 100 if duplicate else 100 * page
            return httpx.Response(200, json={'success': True, 'data': {
                'currentPage': page, 'totalPage': total, 'resultList': [
                    {'symbol': 'BTC_USDT', 'settleTime': timestamp, 'fundingRate': '0.001'}]}})
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            result = mexc_funding_history('BTC_USDT', 0, 300, client=client)
        assert result['status'] == 'unavailable' and result['records'] == []


def test_exness_never_invents_missing_provenance_or_swap_units():
    costs = exness_cost_observation('EURUSD', 123, bid='1.10', ask='1.12', swap_long='-2', swap_short='1', source='broker', account_scope='demo')
    assert costs['spread']['value'] == '0.02'
    assert costs['swap']['status'] == 'unavailable'
    assert exness_cost_observation('EURUSD', 123, bid='1', ask='2')['spread']['status'] == 'unavailable'
    costs = exness_cost_observation('EURUSD', 123, bid='2', ask='1', swap_long='-2', swap_short='0', swap_unit='points', source='broker', account_scope='demo')
    assert costs['spread']['status'] == 'unavailable'
    assert costs['swap']['short'] == '0'
