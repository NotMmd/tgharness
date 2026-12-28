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


def profile_sample(name):
    # No daemon or Telegram calls: start a fresh bridge, list once, sample its RSS.
    case = Wire()
    case.setUp()
    try:
        case.configure()
        flags = ["--profile", name] if name else []
        start = time.perf_counter()
        case.open_mcp("--allow", ALLOW, *flags)
        tools = case.rpc("tools/list")["result"]["tools"]
        elapsed = (time.perf_counter() - start) * 1000
        rss = memory(case.proc.pid)["VmRSS"]
        names = {tool["name"] for tool in tools}
        case.assertEqual(len(names), len(tools))
        case.assertTrue({"tg_history", "tg_inspect", "tg_accounts", "tg_status"} <= names)
        case.assertFalse(names & {"tg_send", "tg_download", "tg_limits_set"})
        return tools, elapsed, rss
    finally:
        if not case.doCleanups():
            raise RuntimeError("Profile benchmark cleanup failed")


def profiles(rounds=8, names=("minimal", "reader", "assistant", "full")):
    from tgharness.core.budget import encoding
    samples = {name: [] for name in names}
    catalogs = {}
    for i in range(rounds):
        index = i % len(names)
        for name in names[index:] + names[:index]:
            tools, elapsed, rss = profile_sample(name)
            if catalogs.setdefault(name, tools) != tools:
                raise RuntimeError("Unstable profile catalog")
            samples[name].append((elapsed, rss))
    # Tokenization is outside both the timed region and the child process.
    enc = encoding("o200k_base")
    result = {}
    for name, tools in catalogs.items():
        doc = json.dumps(tools, ensure_ascii=False, separators=(",", ":"))
        times, rss = zip(*samples[name])
        result[name or "default"] = dict(tools=len(tools), utf8_bytes=len(doc.encode()),
                                        o200k_base=len(enc.encode_ordinary(doc)),
                                        median_startup_to_list_ms=round(statistics.median(times), 2),
                                        median_rss_kib=statistics.median(rss))
    return {"scope": "One read-only chat; compact tools array only. Rotating fresh processes; "
                     "bridge RSS just after tools/list. No daemon or Telegram calls.",
            "rounds": rounds, "profiles": result}


if __name__ == "__main__":
    import argparse
    from importlib.metadata import version
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profiles", action="store_true", help="compare profiles with prepared o200k_base ranks")
    args = parser.parse_args()
    report = profiles() if args.profiles else {
        "scope": "Sequential stdio; real IPC, synthetic Telegram, local budgets explicitly skipped. "
                 "5 warmups per method excluded. Memory in KiB for the bridge only; excludes daemon and client.",
        **benchmark()}
    print(json.dumps({"environment": {"python": sys.version.split()[0], "sdk": version("mcp"),
                                     "platform": sys.platform},
                      **report}, indent=2))
