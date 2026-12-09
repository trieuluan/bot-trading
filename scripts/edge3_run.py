"""EDGE3 two-lock exploratory runner. Never queries old holdout rows."""
import argparse
import hashlib
import json
import os
import sqlite3
import subprocess
from dataclasses import asdict
from pathlib import Path

from app.market import Candle
from app.research_candles import data_dir
from scripts.edge3_eval import evaluate
from scripts.edge3_sim import events
from scripts.edge3_regime_study import build_manifest, digest, seal_manifest, verify_manifest

ROOT = Path(__file__).resolve().parents[1]
END = 1768694400
ORIGIN = 1609459200
PREREG_DIR = Path('/Users/louis/.hivedeck/artifacts/bdaf4b8f-32d2-43e3-83b7-7487802819c2/8d49fa37-6fbc-4cfd-895f-6c44ff99628b')
PRELOCK = Path('/Users/louis/.hivedeck/artifacts/58f8b2e2-ea31-4975-bc18-8b0b95f977a1/433c1355-d6b9-4e50-b14e-61a871ae10f5/edge1-trial-prelock.json')
FILES = ('scripts/edge3_run.py', 'scripts/edge3_sim.py', 'scripts/edge3_eval.py', 'scripts/edge3_regime_study.py', 'backend/app/research_validation.py', 'backend/app/market.py', 'backend/app/research_candles.py')


def sha(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1024*1024), b''):
            h.update(block)
    return h.hexdigest()


def lock_a(path):
    commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
    for name in FILES:
        status = subprocess.run(['git', 'diff', '--quiet', 'HEAD', '--', name], cwd=ROOT)
        if status.returncode or subprocess.run(['git', 'ls-files', '--error-unmatch', name], cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode:
            raise ValueError('code must be committed: ' + name)
    if sha(PREREG_DIR/'edge2-prereg.json') != 'cebe106d8d8a89143cf468c77eed6b5dcea8ed3237100c30ecdb9f68d977e007':
        raise ValueError('EDGE2 prereg hash mismatch')
    manifest = build_manifest(PREREG_DIR/'edge2-prereg.json', PRELOCK, PREREG_DIR/'edge1_reference.py')
    manifest.update(status='exploratory', code_commit=commit, code_hashes={x: sha(ROOT/x) for x in FILES})
    manifest.pop('execution_implemented', None)
    return seal_manifest(path, manifest)


def check_a(path):
    a = verify_manifest(path)
    if a.get('status') != 'exploratory' or any(sha(ROOT/x) != h for x, h in a['code_hashes'].items()):
        raise ValueError('manifest A or code changed')
    return a


def snapshot(a_path, snapshot_path, b_path):
    a = check_a(a_path)
    if Path(snapshot_path).exists() or Path(b_path).exists():
        raise FileExistsError('snapshot or B already exists')
    src = sqlite3.connect((data_dir()/'mexc-public.sqlite').resolve().as_uri()+'?mode=ro', uri=True)
    out = sqlite3.connect(snapshot_path)
    try:
        out.execute('CREATE TABLE candles(symbol TEXT, time INTEGER, open REAL, high REAL, low REAL, close REAL, volume REAL)')
        for symbol in a['universe']:
            cursor = src.execute('SELECT symbol,time,open,high,low,close,volume FROM candles WHERE symbol=? AND interval=? AND time<? ORDER BY time', (symbol+'_USDT', 'Hour4', END))
            while batch := cursor.fetchmany(4096):
                out.executemany('INSERT INTO candles VALUES (?,?,?,?,?,?,?)', batch)
        out.commit()
    finally:
        src.close()
        out.close()
    os.chmod(snapshot_path, 0o444)
    return seal_manifest(b_path, {'manifest_a_sha256': digest(a), 'snapshot_sha256': sha(snapshot_path), 'exclusive_end': END, 'funding': '0 estimated'})


def run(a_path, b_path, snapshot_path, output):
    a, b = check_a(a_path), verify_manifest(b_path)
    if b['manifest_a_sha256'] != digest(a) or b['snapshot_sha256'] != sha(snapshot_path):
        raise ValueError('manifest B or snapshot mismatch')
    trials = {str(i): [] for i in range(1, 7)}
    baselines = {str(i): [] for i in range(1, 7)}
    db = sqlite3.connect(Path(snapshot_path).resolve().as_uri()+'?mode=ro&immutable=1', uri=True)
    try:
        for symbol in a['universe']:
            bars = [Candle(*row) for row in db.execute('SELECT time,open,high,low,close,volume FROM candles WHERE symbol=? AND time<? ORDER BY time', (symbol+'_USDT', END))]
            for feature, h in (('dist_sma20', 6), ('dist_ema20', 3), ('dist_ema20', 6)):
                rows = [e for e in events(symbol, bars, feature, h, as_of=END) if e['end'] < END]
                for trial in a['trials']:
                    cfg = trial['config']
                    if cfg['signal'] == feature and cfg['horizon'] == h:
                        key = trial['id']
                        baselines[key].extend(rows)
                        trials[key].extend(e for e in rows if e['regime'] == cfg['regime'])
    finally:
        db.close()
    result = evaluate(trials, baselines, origin=ORIGIN, end=END, config_hashes={x['id']: x['config_sha256'] for x in a['trials']})
    result['folds'] = [asdict(x) for x in result['folds']]
    result.update(manifest_a_sha256=digest(a), manifest_b_sha256=digest(b), snapshot_sha256=sha(snapshot_path))
    if result['snapshot_sha256'] != b['snapshot_sha256']:
        raise ValueError('snapshot changed during evaluation')
    Path(output).write_text(json.dumps(result, indent=2, allow_nan=False)+'\n')


def main():
    p = argparse.ArgumentParser()
    p.add_argument('action', choices=('lock-a', 'snapshot', 'run'))
    p.add_argument('--a', required=True)
    p.add_argument('--b')
    p.add_argument('--snapshot')
    p.add_argument('--output')
    args = p.parse_args()
    if args.action == 'lock-a':
        print(lock_a(args.a))
    elif args.action == 'snapshot':
        print(snapshot(args.a, args.snapshot, args.b))
    else:
        run(args.a, args.b, args.snapshot, args.output)


if __name__ == '__main__':
    main()
