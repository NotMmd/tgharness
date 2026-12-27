"""Offline MCP output comparison, not network latency or model billing.

Run with installed Python -I, MCP extra, and prepared o200k_base ranks.
"""
import json
from pathlib import Path
import sys

from tgharness.core import limits
from tgharness.core.budget import encoding

sys.path.insert(0, str(Path(__file__).resolve().parent))
from e2e.test_mcp_stdio import ALLOW, CHAT, Wire


def measure():
    enc = encoding("o200k_base")

    def count(response):
        assert response["ok"], response["error"]
        return len(enc.encode_ordinary(json.dumps(response, ensure_ascii=False, separators=(",", ":"))))

    case = Wire()
    case.setUp()
    try:
        case.configure()
        sessions = case.home / "sessions"
        ledger = sessions / ".tgharness-checkpoints" / "streams.json"
        limits.configure(sessions / "office.session", {"burst": 12})
        case.start_server()
        case.open_mcp("--allow", ALLOW, "--checkpoints")
        scope = dict(account="work", chat_id=CHAT, consumer="daily")
        baseline = case.tool("changes", **scope, since_last=True, backfill=20, limit=20)
        assert len(baseline["data"]) == 20
        first_ack = case.tool("changes", **scope, ack=baseline["meta"]["ack"])
        assert first_ack["meta"]["committed"] == "49"
        (case.home / "new-arrivals").touch()
        page = case.tool("changes", **scope, since_last=True, limit=20)
        pending_bytes = ledger.stat().st_size
        ack = case.tool("changes", **scope, ack=page["meta"]["ack"])
        assert ack["meta"]["committed"] == "51"
        history = case.tool("history", account="work", chat_id=CHAT, limit=20)
        assert len(history["data"]) == 20
        rows = [{k: v for k, v in row.items() if k != "ref"} for row in page["data"]]
        assert [row["id"] for row in rows] == ["50", "51"]
        assert rows == history["data"][:2][::-1]
        total = count(page) + count(ack)
        return dict(metric="o200k_base compact structuredContent", offline=True,
                    initialization_with_ack=count(baseline) + count(first_ack),
                    history_20=count(history), changes_2=count(page), ack=count(ack), changes_with_ack=total,
                    poll_reduction_pct=round(100 * (1 - total / count(history)), 1),
                    pending_bytes=pending_bytes, committed_bytes=ledger.stat().st_size)
    finally:
        case.doCleanups()


if __name__ == "__main__":
    print(json.dumps(measure(), indent=2))
