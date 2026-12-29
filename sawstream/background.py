"""Run cancellable waits around blocking network calls."""

import asyncio
import threading
from concurrent.futures import Future


async def background(function, *args, **kwargs):
    future = Future()

    def run():
        if not future.set_running_or_notify_cancel():
            return
        try:
            future.set_result(function(*args, **kwargs))
        except Exception as error:
            future.set_exception(error)

    threading.Thread(target=run, daemon=True).start()
    return await asyncio.wrap_future(future)
