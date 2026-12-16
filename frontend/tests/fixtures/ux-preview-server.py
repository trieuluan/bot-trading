import json
import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

scenario_file = Path(os.environ.get('UX_PREVIEW_SCENARIO', '/dev/null'))

class Handler(BaseHTTPRequestHandler):
    def respond(self, status, body, cookie=None):
        payload = json.dumps(body).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(payload)))
        if cookie:
            self.send_header('Set-Cookie', cookie)
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers.get('Content-Length', 0))) or b'{}')
        if self.path == '/api/auth/login' and data.get('password') == 'synthetic-preview':
            self.respond(200, {'ok': True}, 'fixture_session=ok; HttpOnly; SameSite=Strict; Path=/')
        elif self.path == '/api/auth/login' and data.get('password') == 'rate-limit':
            self.respond(429, {'detail': 'Too many attempts'})
        elif self.path == '/api/auth/login' and data.get('password') == 'slow-check':
            time.sleep(1.5)
            self.respond(401, {'detail': 'Invalid credentials'})
        else:
            self.respond(401, {'detail': 'Invalid credentials'})

    def do_GET(self):
        path = urlsplit(self.path).path
        signed_in = 'fixture_session=ok' in self.headers.get('Cookie', '')
        if path == '/api/auth/status':
            return self.respond(200, {'required': True, 'authenticated': signed_in})
        if not signed_in:
            return self.respond(401, {'detail': 'Authentication required'})
        scenario = scenario_file.read_text().strip() if scenario_file.exists() else 'blocked'
        halted = scenario == 'halted'
        live = scenario == 'live'
        enabled = not live
        def control(env, active):
            return {'environment': env, 'enabled': active, 'mode': 'open' if active else 'manage_only', 'changed_by': None, 'changed_at': None, 'reason': None}
        unavailable = {'value': None, 'status': 'unavailable', 'source': 'fixture', 'reason': 'Dữ liệu mô phỏng'}
        observed = {'value': scenario == 'allowed', 'status': 'observed', 'source': 'fixture', 'reason': 'Quan sát lịch sử', 'as_of': 1797440520}
        if path.startswith('/api/controls/') and path.endswith('/caps'):
            caps = {'risk_per_trade': .005, 'risk_per_pair': .02, 'risk_total': .04, 'beta_max': 3, 'gross_max': 2, 'daily_loss': .05, 'daily_loss_mode': 'would_halt'}
            epoch = {'id': 1, 'created_at': '2026-12-16T12:00:00Z', 'created_by': 'fixture', 'reason': None, 'caps': caps, 'above_default': False, 'prev_epoch_id': None, 'run_seconds': 0}
            return self.respond(200, {'defaults': caps, 'current': epoch, 'history': [epoch], 'locked': True})
        if path.startswith('/api/workspaces/') and path.endswith('/candles'):
            base = 1797400000
            candles = [
                {'time': base + i * 14400, 'open': 2.95 + i * 0.005, 'high': 3.01 + i * 0.005, 'low': 2.93 + i * 0.005, 'close': 2.99 + i * 0.005, 'volume': 1200}
                for i in range(20)
            ]
            return self.respond(200, {'candles': candles, 'has_more': False, 'backfill_available': False})
        if path == '/api/workspaces':
            return self.respond(200, [{'id': 'mexc-paper', 'name': 'MEXC Paper'}, {'id': 'exness-demo', 'name': 'Exness Demo'}])
        responses = {
            '/api/controls': {'controls': [control('futures_paper', True), control('forex_demo', enabled), control('forex_live', live)], 'halt': {'latched': halted}, 'active_forex_environment': 'forex_live' if live else 'forex_demo', 'forex_accounts': {'forex_demo': 'DEMO-88412', 'forex_live': 'LIVE-90210'}, 'account_capitals': {'forex_demo': {'equity': 10000, 'balance': 10000, 'used_margin': 42.5, 'free_margin': 9957.5, 'currency': 'USD'}, 'forex_live': {'equity': 2500, 'balance': 2500, 'currency': 'USD'}}},
            '/api/system/demo-health': {'entry_authorized': scenario == 'allowed', 'entry_authorization_reason': 'Công tắc bật, không HALT, C6 xác minh sửa SL hợp lệ và Heartbeat H4 tươi.' if scenario == 'allowed' else 'C6 chưa xác minh quyền đặt/sửa SL trên phiên hiện tại (stop_management_available = false).', 'as_of': 1797440520, 'stop_management_available': observed, 'intent_cancellation_rate': unavailable},
            '/api/risk/status': {'halted_all': halted, 'halt_latch': {'value': halted}, 'daily_loss': unavailable, 'btc_beta_cluster': unavailable, 'gross_notional': unavailable},
            '/api/risk/environments': {'as_of': 1797440520, 'halted': halted, 'environments': {}},
            '/api/brain/overview': {
                'as_of': 1797440520,
                'pairs': [
                    {
                        'symbol': 'NEAR/USDT',
                        'env': 'paper',
                        'price': 2.996,
                        'change_24h_pct': -1.2,
                        'spread': 0.001,
                        'funding_rate': 0.0001,
                        'primary_strategy_id': 'donchian_ts_momentum',
                        'primary_timeframe': 'H4',
                        'eval_state': 'ready',
                        'summary_text': 'Donchian SHORT · thoát động Kênh 10 H4',
                        'risk_used_pct': 0.5,
                        'risk_cap_pct': 4.0,
                        'order_risk_pct': 0.5,
                        'pending_order_id': '134',
                        'evaluations': {
                            'donchian_ts_momentum': {
                                'strategy_id': 'donchian_ts_momentum',
                                'timeframe': 'H4',
                                'state': 'ready',
                                'side': 'short',
                                'entry': 2.996,
                                'stop': 3.058,
                                'target': None,
                                'size': 10,
                                'size_unit': 'NEAR',
                                'checklist': [],
                                'traces': [],
                                'blocked_reason': None,
                                'summary': 'Donchian SHORT · thoát động Kênh 10 H4',
                                'execution': {
                                    'position_status': 'open',
                                    'tp1': None,
                                    'tp_source': None,
                                    'nearest_obstacle': 2.842,
                                    'room_to_run_r': 2.48,
                                },
                            },
                        },
                    }
                ],
            },
            '/api/orders/unified': {
                'items': [
                    {'id': '134', 'symbol': 'NEAR/USDT', 'market': 'futures', 'environment': 'paper', 'strategy': 'donchian_ts_momentum v1.2.0', 'side': 'SHORT', 'status': 'pending', 'entry': 2.996, 'stop': 3.058, 'target': None, 'exit': None, 'fee_total': 0, 'net_pnl': 0, 'opened_at': 1797436800, 'closed_at': None, 'risk_pct': 0.5, 'r_multiple': None},
                    {'id': 'EX-D-88', 'symbol': 'EUR/USD', 'market': 'forex', 'environment': 'demo', 'strategy': 'ema_pullback v1.1.0', 'side': 'SHORT', 'status': 'open', 'entry': 1.08468, 'stop': 1.08820, 'target': 1.07764, 'exit': None, 'fee_total': -1.2, 'net_pnl': 24.5, 'opened_at': 1797422400, 'closed_at': None, 'risk_pct': 0.5, 'r_multiple': 0.8},
                    {'id': 'EX-D-81', 'symbol': 'EUR/JPY', 'market': 'forex', 'environment': 'demo', 'strategy': 'ema_pullback v1.1.0', 'side': 'LONG', 'status': 'closed', 'entry': 173.85, 'stop': 173.10, 'target': 174.788, 'exit': 174.788, 'fee_total': -1.4, 'net_pnl': 48.2, 'opened_at': 1797393600, 'closed_at': 1797408000, 'risk_pct': 0.5, 'r_multiple': 1.25},
                    {'id': '129', 'symbol': 'ARB/USDT', 'market': 'futures', 'environment': 'paper', 'strategy': 'bb_squeeze_breakout v1.0.0', 'side': 'LONG', 'status': 'closed', 'entry': 0.8420, 'stop': 0.8210, 'target': 0.8840, 'exit': None, 'fee_total': -0.8, 'net_pnl': -12.4, 'opened_at': 1797379200, 'closed_at': 1797393600, 'risk_pct': 0.5, 'r_multiple': -0.5},
                ],
                'total': 4,
                'offset': 0,
                'limit': 25,
            },
            '/api/analytics/summary': {
                'as_of': 1797440520,
                'min_sample_threshold': 100,
                'accounts': [
                    {
                        'environment': 'paper',
                        'account': 'mexc_paper',
                        'account_id': 'Ví ảo #1',
                        'currency': 'USDT',
                        'cost_basis': 'independence_unverified',
                        'equity': 5000.0,
                        'balance': 4982.4,
                        'closed_trades': 332,
                        'independent_sample_count': None,
                        'low_sample': True,
                        'realized_pnl': 194.2,
                        'expectancy_r': 0.14,
                        'fee_drag': 42.1,
                        'fee_sample_count': 332,
                        'max_drawdown': -88.5,
                        'equity_curve': [],
                    },
                    {
                        'environment': 'demo',
                        'account': 'exness_demo',
                        'account_id': 'DEMO-88412',
                        'currency': 'USD',
                        'cost_basis': 'verified',
                        'is_active_account': True,
                        'equity': 10000.0,
                        'balance': 9975.0,
                        'closed_trades': 24,
                        'independent_sample_count': 19,
                        'low_sample': True,
                        'realized_pnl': -25.0,
                        'expectancy_r': -0.05,
                        'fee_drag': None,
                        'fee_sample_count': 0,
                        'max_drawdown': -64.0,
                        'equity_curve': [],
                    },
                    {
                        'environment': 'paper',
                        'account': 'mexc_paper_oos',
                        'account_id': 'Tập đối soát OOS',
                        'currency': 'USDT',
                        'cost_basis': 'verified',
                        'equity': 5210.0,
                        'balance': 5210.0,
                        'closed_trades': 184,
                        'independent_sample_count': 118,
                        'low_sample': False,
                        'realized_pnl': 210.0,
                        'expectancy_r': 0.22,
                        'fee_drag': 31.8,
                        'fee_sample_count': 184,
                        'max_drawdown': -72.0,
                        'equity_curve': [],
                    },
                ],
                'equity_curves': {},
            },
            '/api/system/time': {'server_time': 1797440520},
            '/api/system/runner': {
                'heartbeat': {'value': 1797440520, 'status': 'observed', 'source': 'fixture'},
                'queue': {'value': 0, 'status': 'observed', 'source': 'fixture'},
                'stale_quote': {'value': 0, 'status': 'observed', 'source': 'fixture'},
                'missing_candle': {'value': 0 if scenario == 'runner_healthy' else 4, 'status': 'unavailable', 'source': 'fixture', 'reason': 'Runner heartbeat quá hạn >120s hoặc API /api/system/runner chưa kết nối.'} if scenario == 'runner_unavailable' else {'value': 0 if scenario == 'runner_healthy' else 4, 'status': 'observed', 'source': 'fixture'},
                'missing_candle_details': {'value': None, 'status': 'unavailable', 'source': 'fixture', 'reason': 'Chưa có telemetry'} if scenario == 'runner_unavailable' else {'value': [] if scenario == 'runner_healthy' else [
                    {'symbol': 'EUR/USD', 'timeframe': 14400, 'reason': 'missing_candle:gap', 'candle_close': 1797436800, 'missing_candles': [1797422400]},
                    {'symbol': 'NEAR/USDT', 'timeframe': 14400, 'reason': 'missing_candle:stale_last', 'candle_close': 1797436800, 'missing_candles': []},
                    {'symbol': 'XAU/USD', 'timeframe': 14400, 'reason': 'missing_candle:gap', 'candle_close': 1797422400, 'missing_candles': [1797393600, 1797408000]},
                    {'symbol': 'SOL/USDT', 'timeframe': 900, 'reason': 'missing_candle:no_data_yet', 'candle_close': 1797435900, 'missing_candles': []},
                ], 'status': 'observed', 'source': 'fixture'},
                'candle_lag': {'value': '180ms', 'status': 'observed', 'source': 'fixture'},
                'worker_status': {'value': 'running', 'status': 'observed', 'source': 'fixture'},
            },
        }
        if path not in responses:
            return self.respond(404, {'detail': 'Fixture chưa hỗ trợ endpoint này'})
        return self.respond(200, responses[path])

ThreadingHTTPServer(('127.0.0.1', 18971), Handler).serve_forever()
