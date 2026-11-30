"""Run the meter in an event loop on a background thread. Used by the runner (synchronous code)."""

from __future__ import annotations

import asyncio
import threading

from aiohttp import web

from .proxy import Meter
from .records import Tag


class MeterServer:
    def __init__(self, meter: Meter, host: str = "127.0.0.1", port: int = 0) -> None:
        self.meter = meter
        self.host = host
        self.port = port
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._runner: web.AppRunner | None = None
        self._ready = threading.Event()
        self._startup_error: BaseException | None = None

    def base_url(self, tag: Tag | None = None) -> str:
        return f"http://{self.host}:{self.port}" + (tag.path_prefix if tag else "")

    def set_tag(self, tag: Tag | None) -> None:
        self.meter.current_tag = tag

    async def _start(self) -> None:
        await self.meter.start()
        self._runner = web.AppRunner(self.meter.make_app(), access_log=None)
        await self._runner.setup()
        site = web.TCPSite(self._runner, self.host, self.port)
        await site.start()
        sockets = site._server.sockets if site._server else []  # type: ignore[union-attr]
        self.port = sockets[0].getsockname()[1]

    async def _stop(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
        await self.meter.close()

    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._start())
        except BaseException as e:  # pass startup failures back to the caller
            self._startup_error = e
            self._ready.set()
            loop.close()
            return
        self._ready.set()
        loop.run_forever()
        pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
        for t in pending:
            t.cancel()
        loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        loop.run_until_complete(loop.shutdown_asyncgens())
        loop.close()

    def start(self) -> "MeterServer":
        self._thread = threading.Thread(target=self._run, name="sob-meter", daemon=True)
        self._thread.start()
        self._ready.wait(30)
        if self._startup_error is not None:
            raise RuntimeError(f"meter failed to start: {self._startup_error}")
        return self

    def stop(self) -> None:
        if self._loop is not None and self._thread is not None and self._thread.is_alive():
            # finish server cleanup while the loop is still running, then stop the loop
            asyncio.run_coroutine_threadsafe(self._stop(), self._loop).result(30)
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join(30)

    def __enter__(self) -> "MeterServer":
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()
