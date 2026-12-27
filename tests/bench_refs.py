"""Offline: bounded history projection and real MCP stdio on synthetic messages.

Use installed Python with -I and the prepared o200k_base tokenizer. The working
set is traced Python allocation, NOT resident memory of a real Telegram client.
"""
import asyncio
import gc
import json
import sys
import tracemalloc
from pathlib import Path
from types import SimpleNamespace as Obj

from tgharness.core.budget import encoding
from tgharness.core.history import history_page
from tgharness.core.refs import parse_ref

sys.path.insert(0, str(Path(__file__).resolve().parent))
from e2e.test_mcp_stdio import ALLOW, CHAT, Wire


class Source:
    async def get_me(self):
        return Obj(id=202)

    async def get_chat_history(self, chat, *, min_id, **kwargs):
        for n in range(min_id + 1, min_id + 101):
            yield Obj(id=n, chat=Obj(id=chat), text="سلام 👋", is_topic_message=True, message_thread_id=7)


async def project_pages(start, stop):
    source = Source()
    for lo in range(start, stop, 100):
        args = dict(chat_id=int(CHAT), min_id=lo, limit=100, refs=True, view="brief", reverse=True)
        rows, _ = await history_page(source, args, "work")
        assert len(rows) == 100
        for n, row in enumerate(rows, lo + 1):
            assert parse_ref(row["ref"]) == (202, int(CHAT), n, 7)


async def memory():
    await project_pages(0, 1000)
    gc.collect()
    tracemalloc.start()
    samples = []
    for lo in (0, 50000):
        await project_pages(lo, lo + 50000)
        gc.collect()
        samples.append(tracemalloc.get_traced_memory()[0])
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    return dict(rows=100000, page_size=100, traced_bytes_at_50k_and_100k=samples, peak_traced_bytes=peak)


def wire_counts():
    enc = encoding("o200k_base")
    case = Wire()
    case.setUp()
    try:
        case.configure()
        case.start_server()
        case.open_mcp("--allow", ALLOW)
        samples = {}
        for mode in ("default", "refs", "short_refs"):
            flags = {} if mode == "default" else {mode: True}
            result = case.tool("history", account="work", chat_id=CHAT, limit=20, **flags)
            assert result["ok"] and len(result["data"]) == 20
            rows = result["data"]
            if not flags:
                plain = rows
            else:
                assert all(r["ref"].startswith("m1:" if mode == "refs" else "msg_") for r in rows)
                assert [{k: v for k, v in r.items() if k != "ref"} for r in rows] == plain
            data = json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
            samples[mode] = len(enc.encode_ordinary(data))
        return samples
    finally:
        if not case.doCleanups():
            raise RuntimeError("Offline benchmark cleanup failed")


if __name__ == "__main__":
    print(json.dumps({"history": asyncio.run(memory()), "data_tokens_20_rows_o200k_base": wire_counts()}))
