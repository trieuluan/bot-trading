#!/usr/bin/env python3
"""EDGE2 data adapter. Historical period only; refuses holdout data."""
import json
import os
import sys
from pathlib import Path
import edge1_reference as ref
import edge2_stats as stats

START = ref.SPLIT1
END = ref.SPLIT2

def historical():
    root = os.environ.get('RESEARCH_DATA_DIR')
    if not root:
        raise SystemExit('RESEARCH_DATA_DIR is required')
    ref.DB = Path(root)
    results = {c: [] for c in stats.CANDIDATES}
    for venue, syms in [('futures', ref.FUT), ('forex', ref.FX)]:
        keys = [c for c in stats.CANDIDATES if c[0] == venue]
        for sym in syms:
            data = ref.load_futures(sym, 'H4', END) if venue == 'futures' else ref.load_fx(sym, END)
            if not data['t']:
                continue
            features, step = ref.compute_features(data, 'H4', venue, None)
            times = data['t']
            rates = [(ms / 1000, value) for ms, value in data['fund']] if venue == 'futures' else []
            for h in sorted({c[4] for c in keys}):
                for i in range(ref.WARM, len(times) - h):
                    j = i + h
                    if times[i] < START or times[j] + step > END:
                        continue
                    if any(times[k + 1] - times[k] != step for k in range(i, j)):
                        continue
                    f = features[i]
                    if f is None:
                        continue
                    entry, exit = times[i + 1], times[j] + step
                    ret = data['c'][j] / data['o'][i + 1] - 1
                    for key in keys:
                        _, _, feat, label, horizon, direction = key
                        if h != horizon:
                            continue
                        selected = f.get(feat) == int(label[1:])
                        if venue == 'futures':
                            funding, estimated = stats.funding_estimate(rates, entry, exit)
                            eb = ea = data['o'][i+1]
                            xb = xa = data['c'][j]
                        else:
                            funding, estimated = 0, True
                            eb, ea = data['bo'][i+1], data['ao'][i+1]
                            xb, xa = data['bc'][j], data['ac'][j]
                        base = stats.net_return(venue, direction, eb, ea, xb, xa, funding)
                        stress = stats.net_return(venue, direction, eb, ea, xb, xa, funding, True)
                        results[key].append(dict(symbol=sym, signal=times[i], start=entry, end=exit,
                            ret=ret, selected=selected, base_net=base, stress_net=stress,
                            estimated_cost=int(estimated)))
            print('processed', venue, sym, flush=True)
    return results

def main():
    events = historical()
    out = []
    for key, rows in events.items():
        result = stats.summarize_period(rows, key[-1], START, END)
        out.append({'candidate': key, 'result': result})
    path = Path(os.environ['HIVEKANBAN_ARTIFACTS_DIR']) / 'edge2-historical-check.json'
    with path.open('w') as f:
        json.dump(out, f, indent=2, allow_nan=False)
    print('wrote', path)

if __name__ == '__main__':
    if sys.argv[1:] != ['--historical']:
        raise SystemExit('Only --historical is allowed; holdout is blocked')
    main()
