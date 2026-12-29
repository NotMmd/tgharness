"""Compare direct and incremental reads through an offline MCP monitor.

Run with installed Python -I, MCP extra and prepared o200k_base. Counts compact
structured replies only, not requests, definitions, model billing or latency.
"""
import json
from pathlib import Path
from statistics import median
import sys

from tgharness.core.budget import encoding

sys.path.insert(0, str(Path(__file__).resolve().parent))
from e2e.test_mcp_stdio import ALLOW, CHAT, Wire


def session():
    enc = encoding("o200k_base")
    case = Wire()
    case.setUp()
    try:
        case.configure()
        (case.home / "review-window").touch()
        case.start_server()
        case.open_mcp("--allow", ALLOW, "--checkpoints", "--tools", "tg_changes,tg_inspect,tg_history")
        tools = case.rpc("tools/list")["result"]["tools"]
        steps = []
        window = {}
        calls = []

        def read(op, **kwargs):
            # Bypass local pacing only in this paired, synthetic comparison.
            if "ref" not in kwargs:
                kwargs["chat_id"] = CHAT
            result = case.tool(op, account="work", no_rate_limit=True, **kwargs)
            assert result["ok"] and not result["meta"].get("partial"), result["error"]
            text = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
            calls.append((op, len(enc.encode_ordinary(text))))
            return result

        def changes(**kwargs):
            return read("changes", consumer="monitor", recheck=20, **kwargs)

        def retain(rows):
            for row in rows:
                window[row["id"]] = {k: v for k, v in row.items() if k != "ref"}
            for key in sorted(window, key=int, reverse=True)[20:]:
                del window[key]

        def compare(label):
            adaptive = calls.copy()
            calls.clear()
            expected = read("history", limit=20)["data"]
            actual = [window[k] for k in sorted(window, key=int, reverse=True)]
            assert len(expected) == 20 and actual == expected, label
            steps.append(dict(step=label, direct=calls.copy(), adaptive=adaptive))
            calls.clear()

        def poll(label, **start):
            page = changes(since_last=True, limit=20, **start)
            meta = page["meta"]
            assert not meta["has_more"]
            if window:
                assert set(window) == set(meta["coverage"]["checked"])
            for notice in meta["updates"]:
                if notice["type"] == "edited":
                    # Read the scoped reference, not the text of the notice.
                    ref = notice["ref"]
                    row = read("inspect", ref=ref)["data"]
                    assert row["caption"] == "PRIVATE_EDIT"
                    retain([row])
                else:
                    assert notice["type"] == "reply"
            retain(page["data"])
            if "ack" in meta:
                changes(ack=meta["ack"])
            compare(label)

        poll("cold", backfill=20)
        (case.home / "new-arrivals").touch()
        poll("two arrivals")
        poll("quiet")
        (case.home / "edited").touch()
        poll("edit")
        poll("quiet after edit")
        window.clear()
        retain(read("history", limit=20)["data"])
        compare("lost context")
        poll("quiet after recovery")
        assert tools == case.rpc("tools/list")["result"]["tools"]
        assert not (case.home / "writes").exists()
        result = {"steps": steps}
        for mode in ("direct", "adaptive"):
            costs = [cost for step in steps for _, cost in step[mode]]
            result[mode] = dict(tokens=sum(costs), calls=len(costs))
        return result
    finally:
        if not case.doCleanups():
            raise RuntimeError("Benchmark cleanup failed")


if __name__ == "__main__":
    runs = [session() for _ in range(3)]
    totals = {mode: median(r[mode]["tokens"] for r in runs) for mode in ("direct", "adaptive")}
    print(json.dumps(dict(metric="offline o200k_base compact structuredContent", median_tokens=totals,
                          reduction_pct=round(100 * (1 - totals["adaptive"] / totals["direct"]), 2),
                          matched_snapshots=sum(len(r["steps"]) for r in runs), runs=runs), indent=2))
