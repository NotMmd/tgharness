"""Offline paired warm MCP benchmark. No network, simulated Telegram boundary.

Run with installed Python -I, MCP extra, and prepared o200k_base ranks.
Use isolated aliases to stay within real admission policy without timed sleeps.
"""
import json
import math
import statistics
import sys
import time
from pathlib import Path

from tgharness.core import limits
from tgharness.core.budget import encoding

sys.path.insert(0, str(Path(__file__).resolve().parent))
from e2e.test_mcp_stdio import CHAT, Wire

READS = [{"id": "recent", "op": "history", "args": {"chat_id": CHAT, "limit": 3}},
         {"id": "pins", "op": "pinned", "args": {"chat_id": CHAT, "limit": 1}},
         {"id": "file", "op": "inspect", "args": {"chat_id": CHAT, "message_id": 42}}]


def measure(pairs=20, warmup=2):
    enc = encoding("o200k_base")
    case = Wire()
    case.setUp()
    try:
        names = [f"bench{i:02d}" for i in range(warmup + pairs)]
        case.config.write_text("telegram:\n  api_id: 1\n  api_hash: synthetic\n  default_account: bench00\n  accounts:\n"
                               + "".join(f"    {name}: {{}}\n" for name in names) + "harness:\n  pretty_json: false\n")
        for name in names:
            limits.configure(case.home / "sessions" / (name + ".session"), {"burst": 6})
        case.start_server(expected_startup=dict.fromkeys(names))
        case.open_mcp(*(arg for name in names for arg in ("--allow", name + ":" + CHAT)))
        case.rpc("tools/list")
        stats = {"separate": [], "batch": []}
        tokens = {key: [] for key in stats}
        for index, name in enumerate(names):
            observed = {}
            for mode in (list(stats) if index % 2 else list(reversed(stats))):
                start = time.perf_counter()
                if mode == "separate":
                    responses = [case.tool(row["op"], account=name, **row["args"]) for row in READS]
                    rows = responses
                else:
                    responses = [case.tool("batch", account=name, requests=READS)]
                    rows = responses[0]["data"]
                elapsed = (time.perf_counter() - start) * 1000
                assert rows and len(rows) == len(READS) and all(r["ok"] for r in rows), responses
                observed[mode] = [(r["data"], {k: v for k, v in r["meta"].items() if k not in
                                    ("account", "request_id", "operation", "duration_ms", "transport")}) for r in rows]
                if index >= warmup:
                    stats[mode].append(elapsed)
                    tokens[mode].append(sum(len(enc.encode_ordinary(json.dumps(r, ensure_ascii=False,
                                                      separators=(",", ":")))) for r in responses))
            assert observed["separate"] == observed["batch"]
            assert limits.status(case.home / "sessions" / (name + ".session"))["remaining"]["read"] == 24
        assert not (case.home / "writes").exists()
        return {mode: dict(n=len(vals), median_ms=round(statistics.median(vals), 3),
                           p95_ms=round(sorted(vals)[math.ceil(.95 * len(vals))-1], 3),
                           median_structured_tokens=statistics.median(tokens[mode])) for mode, vals in stats.items()}
    finally:
        if not case.doCleanups():
            raise RuntimeError("Offline cleanup failed")


if __name__ == "__main__":
    print(json.dumps(measure()))
