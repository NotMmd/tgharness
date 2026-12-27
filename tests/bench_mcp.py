"""Linux microbenchmark: warm stdio round trips with a synthetic Telegram boundary.

Run via the installed Python with -I. No session, network or live account is used.
"""
import json
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from e2e.test_mcp_stdio import ALLOW, CHAT, Wire


def memory(pid):
    with open(f"/proc/{pid}/status") as fp:
        return {line.split(":")[0]: int(line.split()[1]) for line in fp
                if line.startswith(("VmRSS:", "VmHWM:", "Threads:"))}


def benchmark():
    case = Wire()
    case.setUp()
    try:
        case.configure()
        case.start_server()
        start = time.perf_counter()
        case.open_mcp("--allow", ALLOW, "--allow", "home:*", "--writes", "reviewed", "--download-mib", "8")
        tools = case.rpc("tools/list")["result"]["tools"]
        report = {"startup_to_list_ms": round((time.perf_counter() - start) * 1000, 2),
                  "tools": len(tools), "loaded": memory(case.proc.pid), "ops": {}}
        calls = [("status", {}), ("history", dict(account="work", chat_id=CHAT, limit=10)),
                 ("context", dict(account="work", link="https://t.me/example/7/42", around=1))]
        for name, params in calls:
            times = []
            for k in range(105):
                start = time.perf_counter()
                result = case.tool(name, **params, **({"no_rate_limit": True} if name != "status" else {}))
                dt = (time.perf_counter() - start) * 1000
                case.assertTrue(result["ok"], result)
                if k >= 5:
                    times.append(dt)
            report["ops"][name] = {"n": len(times), "median_ms": round(statistics.median(times), 3),
                                   "p95_ms": round(sorted(times)[94], 3)}
        report["after"] = memory(case.proc.pid)
        case.assertFalse((case.home / "writes").exists())
        return report
    finally:
        if not case.doCleanups():
            raise RuntimeError("Offline benchmark cleanup failed")


if __name__ == "__main__":
    from importlib.metadata import version
    print(json.dumps({"environment": {"python": sys.version.split()[0], "sdk": version("mcp"),
                                     "platform": sys.platform},
                      "scope": "Sequential stdio; real IPC, synthetic Telegram, local budgets explicitly skipped. 5 warmups per method excluded. "
                               "Memory in KiB for the bridge only; excludes the daemon and benchmark client.",
                      **benchmark()}, indent=2))
