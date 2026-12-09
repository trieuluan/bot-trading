"""FX3 step 0b: read-only pull of Exness DEMO account history. GET only.

Raw dumps go to $RESEARCH_DATA_DIR/fx3/demo-history (outside repo, chmod 600).
Never reads .env.live. Never imports exness_demo_client (mutation code).
Usage: python -m scripts.fx3_demo_history probe|fetch|sanitize [--env PATH]
"""
import argparse
import json
import os
import re
import stat
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from backend.app.exness import ExnessError, ExnessReadOnly

NAMES = ("EXNESS_API_KEY", "EXNESS_PRIVATE_KEY", "EXNESS_ACCOUNT_ID", "EXNESS_API_BASE_URL")
DEFAULT_ENV = Path("/Users/louis/Development/bot-trading/.env")
KINDS = ("deals", "orders")
SECRET_KEYS = re.compile(r"(token|secret|private|api_?key|password|signature)", re.I)

def out_dir():
    root = os.environ.get("RESEARCH_DATA_DIR") or "/Users/louis/Development/bot-trading-data/research"
    path = Path(root) / "fx3" / "demo-history"
    path.mkdir(parents=True, exist_ok=True)
    return path

def load_demo_env(path):
    path = Path(path)
    if path.name != ".env":
        raise SystemExit("refuse: only the demo .env is allowed")
    values = {}
    for line in path.read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip().strip('"').strip("'")
    if values.get("EXNESS_ENVIRONMENT") != "demo":
        raise SystemExit("refuse: EXNESS_ENVIRONMENT != demo")
    missing = [n for n in NAMES if not values.get(n)]
    if missing:
        raise SystemExit("missing " + ", ".join(missing))
    return values

def connect(env_path):
    values = load_demo_env(env_path)
    api = ExnessReadOnly(*(values[n] for n in NAMES))
    api.use_access_point()
    return api

def iso(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def pages(api, kind, start, end):
    params = {"from": iso(start), "to": iso(end), "limit": 200}
    while True:
        page = api.get(f"/v1/history/accounts/{api.account_id}/{kind}", params)
        yield from page.get("items", [])
        if not page.get("has_more"):
            return
        cursor = page.get("next_cursor")
        if not cursor:
            raise ExnessError("history incomplete: missing cursor")
        params = {"cursor": cursor, "limit": 200}

def first_item_time(items):
    stamps = [i.get("event_time") for i in items if i.get("event_time")]
    return min(stamps) if stamps else None

def probe(api):
    """Find earliest returned history by asking for 30-day slices going back. GET only."""
    now = int(time.time())
    report = {"probed_at": iso(now), "kinds": {}}
    for kind in KINDS:
        earliest, empty_run, errors = None, 0, []
        for back in range(0, 60):
            end = now - back * 30 * 86400
            start = end - 30 * 86400
            try:
                items = list(pages(api, kind, start, end))
            except ExnessError as exc:
                errors.append({"slice_end": iso(end), "error": str(exc)[:120]})
                break
            stamp = first_item_time(items)
            if stamp:
                earliest, empty_run = stamp if earliest is None else min(earliest, stamp), 0
            else:
                empty_run += 1
                if empty_run >= 4 and earliest is not None:
                    break
                if empty_run >= 12:
                    break
        report["kinds"][kind] = {"earliest_event": earliest, "earliest_iso": iso(int(datetime.fromisoformat(
            str(earliest).replace("Z", "+00:00")).timestamp())) if isinstance(earliest, str) else earliest,
            "errors": errors}
    return report

def fetch(api, start, end):
    target = out_dir()
    for kind in KINDS:
        rows = []
        cursor = start
        while cursor < end:
            nxt = min(end, cursor + 7 * 86400)  # API rejects ranges > ~14d (HTTP 400)
            rows.extend(pages(api, kind, cursor, nxt))
            cursor = nxt
        path = target / f"{kind}.jsonl"
        with open(path, "w") as handle:
            for row in rows:
                handle.write(json.dumps(row, sort_keys=True) + "\n")
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
        print(kind, len(rows))
    snap = api.get(f"/v1/trading/accounts/{api.account_id}/snapshot")
    path = target / "snapshot.json"
    path.write_text(json.dumps(snap, sort_keys=True))
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    for name, call in (("account", api.account), ("instruments", api.instruments)):
        path = target / f"{name}.json"
        path.write_text(json.dumps(call(), sort_keys=True))
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)

def scrub(value, secrets):
    """Drop secret-named keys, mask account id / key substrings. Returns new object."""
    if isinstance(value, dict):
        return {k: ("<redacted>" if SECRET_KEYS.search(k) else scrub(v, secrets)) for k, v in value.items()
                if k not in ("account_id", "account")}
    if isinstance(value, list):
        return [scrub(v, secrets) for v in value]
    if isinstance(value, str):
        for secret in secrets:
            value = value.replace(secret, "<redacted>")
    return value

def assert_clean(text, secrets):
    for secret in secrets:
        if secret and secret in text:
            raise SystemExit("sanitize failed: secret present in output")
    if re.search(r"\b\d{7,10}\b", text) and os.environ.get("FX3_STRICT_DIGITS"):
        raise SystemExit("sanitize failed: long digit run")

def sanitize(env_path, dest):
    values = load_demo_env(env_path)
    secrets = [values["EXNESS_ACCOUNT_ID"], values["EXNESS_API_KEY"], values["EXNESS_PRIVATE_KEY"]]
    source = out_dir()
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    for kind in KINDS:
        rows = [scrub(json.loads(line), secrets) for line in (source / f"{kind}.jsonl").read_text().splitlines()]
        text = "\n".join(json.dumps(r, sort_keys=True) for r in rows)
        assert_clean(text, secrets)
        (dest / f"demo_A_{kind}.jsonl").write_text(text)

def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("cmd", choices=("probe", "fetch", "sanitize"))
    parser.add_argument("--env", default=str(DEFAULT_ENV))
    parser.add_argument("--days", type=int, default=0)
    parser.add_argument("--dest", default="")
    args = parser.parse_args(argv)
    if args.cmd == "sanitize":
        return sanitize(args.env, args.dest)
    api = connect(args.env)
    if args.cmd == "probe":
        print(json.dumps(probe(api), indent=1))
    else:
        now = int(time.time())
        fetch(api, now - args.days * 86400, now)

if __name__ == "__main__":
    sys.exit(main())
