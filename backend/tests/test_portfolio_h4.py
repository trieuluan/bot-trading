from app.portfolio_research import run_portfolio, run_trials, selected, BetaView
from app.portfolio_simulator import Bar, Carry, Signal, simulate_portfolio


def bar(t, sym='BTC_USDT', p=100.0):
    return Bar(t, sym, (p, p + 1, p - 1, p), (p, p + 1, p - 1, p), 1, 1, .01, .01, 100, 0, 0, .1, 'futures')


def test_per_side_carry_signs():
    for side in (1, -1):
        bars = [bar(0), bar(900), bar(1800), bar(2700)]
        r = simulate_portfolio(bars, [Signal(900, 'BTC_USDT', side, 90 if side == 1 else 110)],
                               [Carry(2700, 'BTC_USDT', -0.5, per_side=True)])
        p = r['positions']['BTC_USDT']
        assert (p['carry'] < 0) == (side == 1)


def test_missing_mark_does_not_latch_when_disabled():
    bars = [bar(0), bar(900), bar(2700)]
    sig = [Signal(900, 'BTC_USDT', 1, 90)]
    assert simulate_portfolio(bars, sig, bar_duration=None)['halted'] is False
    r = simulate_portfolio([bar(0), bar(900), bar(1800, 'ETH_USDT'), bar(2700)], sig, halt_on_missing_mark=False)
    assert r['halted'] is False


def test_h4_native_and_cache_equal():
    bars = [bar(t) for t in range(0, 14400 * 40, 14400)]
    a = run_portfolio(bars, bar_seconds=14400, grid='events')
    cache = {}
    b = run_portfolio(bars, bar_seconds=14400, grid='events', plugin_cache=cache)
    c = run_portfolio(bars, bar_seconds=14400, grid='events', plugin_cache=cache)
    assert a['curve'] == b['curve'] == c['curve']
    assert a['plugin_audit'] == c['plugin_audit']
    assert a['plugin_audit']['donchian_ts_momentum']


def test_beta_view_hides_future():
    v = BetaView({'BTC': [(10, 1.0), (20, 2.0), (30, 3.0)]})
    assert list(v.get('BTC')) == []
    v.advance(20)
    assert list(v.get('BTC')) == [(10, 1.0), (20, 2.0)]


def test_events_boundary_tolerance_for_closed_market():
    from app.portfolio_research import summarize
    monday = 1736121600
    curve = [{'timestamp': t, 'equity': 100.0} for t in range(monday + 14400, monday + 604800 - 14400 + 1, 14400)]
    curve += [{'timestamp': monday + 604800 + 14400 * 3, 'equity': 101.0}]
    assert summarize(curve, 14400, 'events')['weekly'] == []
    curve = [{'timestamp': monday - 14400, 'equity': 100.0}] + curve
    out = summarize(curve, 14400, 'events', 345600)['weekly']
    assert out and out[0]['status'] == 'ok' and out[0]['return'] == 0


def test_final_close_mark_is_covered():
    bars = [bar(t) for t in range(0, 14400 * 5, 14400)]
    r = run_portfolio(bars, bar_seconds=14400)
    assert r['coverage']['missing_marks'] == 0 and r['curve'][-1]['equity'] is not None
