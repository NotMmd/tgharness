"""Compare initial definitions and discovery round trips for the same synthetic history read."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from e2e.test_mcp_stdio import ALLOW, CHAT, Wire
from tgharness.core.budget import encoding


def measure(discovery):
    case = Wire()
    case.setUp()
    try:
        case.configure()
        case.start_server()
        case.open_mcp("--allow", ALLOW, "--profile", "full", *(["--discovery"] if discovery else []))
        tools = case.rpc("tools/list")["result"]["tools"]
        names = {row["name"] for row in tools}
        case.assertEqual("tg_history" in names, not discovery)
        tokenizer = encoding("o200k_base")

        def cost(value):
            doc = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
            return len(tokenizer.encode_ordinary(doc))

        steps = {"initial_tools": cost(tools)}
        if discovery:
            search = case.tool("tool_search", query="history")
            case.assertTrue(search["ok"], search["error"])
            case.assertIn("tg_history", [row["name"] for row in search["data"]])
            steps["search_result"] = cost(search)
            response = case.rpc("tools/call", name="tg_tool_describe", arguments={"name": "tg_history"})
            detail = response["result"]["structuredContent"]
            case.assertTrue(detail["ok"], detail["error"])
            steps["describe_result"] = cost(detail)
        result = case.tool("history", account="work", chat_id=CHAT, limit=10)
        case.assertTrue(result["ok"], result["error"])
        case.assertEqual(len(result["data"]), 10)
        first_calls = case.seq - 1  # exclude the initial tools/list
        again = case.tool("history", account="work", chat_id=CHAT, limit=10)
        case.assertEqual(result["data"], again["data"])
        case.assertFalse((case.home / "writes").exists())
        return result["data"], dict(tools=len(tools), tokens=steps, before_answer=sum(steps.values()),
                                    calls_to_answer=first_calls, repeat_calls=case.seq - 1 - first_calls,
                                    answer_data_tokens=cost(result["data"]))
    finally:
        if not case.doCleanups():
            raise RuntimeError("Benchmark cleanup failed")


if __name__ == "__main__":
    baseline, full = measure(False)
    observed, discovery = measure(True)
    if baseline != observed:
        raise RuntimeError("History data changed")
    print(json.dumps({"scope": "o200k_base, compact initial tools and structured discovery results; "
                      "no duplicate text, requests, relists or model overhead. One chat, read only, synthetic Telegram.",
                      "full": full, "discovery": discovery}, indent=2))
