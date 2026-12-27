"""Synthetic MCP: direct inspection vs. resolving first for a known read.

Count only the compact JSON data in each response, not model cost or latency.
Run with installed MCP and prepared o200k_base: python -I tests/bench_links.py
"""
import json
import sys
from pathlib import Path

from tgharness.core.budget import encoding

sys.path.insert(0, str(Path(__file__).resolve().parent))
from e2e.test_mcp_stdio import ALLOW, Wire


def measure():
    codec = encoding("o200k_base")

    def count(data):
        return len(codec.encode_ordinary(json.dumps(data, ensure_ascii=False, separators=(",", ":"))))

    case = Wire()
    case.setUp()
    try:
        case.configure()
        case.invoke("--agent", "--account", "work", "limits-set", "--burst", "12")
        case.start_server()
        case.open_mcp("--allow", ALLOW, "--allow", "work:-1001111111111")
        samples = {}
        for url in ("t.me/c/1234567890/7/42", "t.me/channel/66?comment=43"):
            common = dict(account="work", view="detail")
            direct = case.tool("inspect", ref=url, **common)
            route = case.tool("resolve", account="work", link=url)
            case.assertTrue(route["ok"], route)
            target = next(a["args"] for a in route["data"]["actions"] if a["op"] == "inspect")
            via_ids = case.tool("inspect", **target, **common)
            for result in (direct, via_ids):
                case.assertTrue(result["ok"], result)
                case.assertEqual(result["meta"]["account"], "work")
                case.assertEqual(result["meta"]["chat"]["id"], target["chat_id"])
                case.assertEqual(result["data"]["id"], str(target["message_id"]))
            case.assertEqual(direct["data"], via_ids["data"])
            one = count(direct["data"])
            two = count(route["data"]) + count(via_ids["data"])
            samples[route["data"]["kind"]] = dict(resolve_then_inspect=two, inspect=one,
                                                  reduction_pct=round(100 * (two - one) / two, 1))
        case.assertFalse((case.home / "writes").exists() or (case.home / "streams").exists())
        return {"synthetic": True, "unit": "o200k_base compact data tokens", "samples": samples}
    finally:
        case.doCleanups()


if __name__ == "__main__":
    print(json.dumps(measure(), indent=2))
