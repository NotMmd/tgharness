"""Offline entry point for subprocess tests; never imported by the package."""

import asyncio
import socket
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch


def deny_network(event, args):
    if event == "socket.__new__" and args[1] != socket.AF_UNIX:
        raise PermissionError("Only Unix sockets are allowed in offline tests")
    if event in {"socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr"}:
        raise PermissionError("DNS is disabled in offline tests")


class OfflineClient:
    def __init__(self, *, name, **kwargs):
        self.name = name

    async def connect(self):
        return True

    async def get_me(self):
        return SimpleNamespace(username=self.name)

    async def send_message(self, chat_id, text, **kwargs):
        with Path("writes").open("a") as log:
            print(self.name, chat_id, file=log)
        if text == "delayed":
            await asyncio.sleep(0.6)
        return SimpleNamespace(id=101)

    async def stop(self):
        pass

    async def get_chat_history(self, chat_id, *, limit, min_id, max_id, reverse, is_scheduled):
        if chat_id in (70000, 2200000):
            yield SimpleNamespace(id=1, chat=SimpleNamespace(id=chat_id), text="A" * chat_id)
            return
        for index, text in enumerate(("می‌رسیم 👋", "ساعت چند؟")[:limit]):
            yield SimpleNamespace(id=42 - index, chat=SimpleNamespace(id=chat_id), text=text)


if __name__ == "__main__":
    sys.addaudithook(deny_network)
    from tgharness.cli import main

    with patch("tgharness.core.client.Client", OfflineClient):
        main()
