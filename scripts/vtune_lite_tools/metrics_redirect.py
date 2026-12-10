# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: MIT
"""Share the recorded loopback port between HTTP redirects and encrypted metrics."""

import asyncio
from concurrent.futures import Future
from contextlib import contextmanager, suppress
import re
import threading


async def _copy(reader, writer):
    while data := await reader.read(65536):
        writer.write(data)
        await writer.drain()


async def _connection(reader, writer, backend):
    upstream = None
    try:
        first = await asyncio.wait_for(reader.readexactly(1), 5)
        if first != b"\x16":  # TLS connections start with a handshake record.
            headers = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
            line = (first + headers).split(b"\r\n", 1)[0]
            match = re.fullmatch(rb"(?:GET|HEAD) (/(?!/)[!-~]*) HTTP/1\.[01]", line)
            if match and b"\\" not in match[1]:
                port = str(writer.get_extra_info("sockname")[1]).encode("ascii")
                response = b"307 Temporary Redirect\r\nLocation: https://localhost:" + port + match[1]
            else:
                response = b"400 Bad Request"
            writer.write(b"HTTP/1.1 " + response + b"\r\nCache-Control: no-store\r\n"
                         b"Referrer-Policy: no-referrer\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
            await writer.drain()
            return
        # Forward the original TLS stream (including WSS) without decrypting it.
        source, upstream = await asyncio.open_connection("127.0.0.1", backend)
        upstream.write(first)
        pumps = [asyncio.create_task(_copy(reader, upstream)), asyncio.create_task(_copy(source, writer))]
        try:
            await asyncio.wait(pumps, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in pumps:
                task.cancel()
            await asyncio.gather(*pumps, return_exceptions=True)
    except (OSError, EOFError, asyncio.TimeoutError, asyncio.LimitOverrunError):
        pass
    finally:
        for stream in (upstream, writer):
            if stream is not None:
                stream.close()
                with suppress(OSError):
                    await stream.wait_closed()


@contextmanager
def metrics_redirect(backend, port):
    ready = Future()

    async def serve():
        stopped = asyncio.Event()
        active = set()

        def accept(reader, writer):
            if len(active) >= 128:
                writer.close()
                return
            task = asyncio.create_task(_connection(reader, writer, backend))
            active.add(task)
            task.add_done_callback(active.discard)

        server = await asyncio.start_server(accept, "localhost", port, limit=16384)
        async with server:
            ready.set_result((asyncio.get_running_loop(), stopped, server.sockets[0].getsockname()[1]))
            await stopped.wait()
            server.close()
            pending = list(active)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

    def run():
        try:
            asyncio.run(serve())
        except Exception as error:
            if not ready.done():
                ready.set_exception(error)
            else:
                raise

    thread = threading.Thread(target=run, name="metrics-redirect")
    thread.start()
    try:
        loop, stopped, public_port = ready.result()
        try:
            yield public_port
        finally:
            loop.call_soon_threadsafe(stopped.set)
    finally:
        thread.join()
