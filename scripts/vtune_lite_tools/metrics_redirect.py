# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: MIT
"""Share the recorded loopback port between HTTP redirects and encrypted metrics."""

import asyncio
from concurrent.futures import Future
from contextlib import AsyncExitStack, contextmanager, suppress
import errno
import re
import socket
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
        async def replies():
            # Bound the wait for the first TLS reply, not the lifetime of a PDF or WSS session.
            writer.write(await asyncio.wait_for(source.readexactly(1), 10))
            await writer.drain()
            await _copy(source, writer)

        pumps = [asyncio.create_task(_copy(reader, upstream)), asyncio.create_task(replies())]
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

        async with AsyncExitStack() as listeners:
            server = await asyncio.start_server(accept, "127.0.0.1", port, limit=16384)
            await listeners.enter_async_context(server)
            servers = [server]
            public_port = server.sockets[0].getsockname()[1]
            if socket.has_ipv6:
                try:
                    ipv6 = await asyncio.start_server(accept, "::1", public_port, limit=16384)
                except OSError as error:
                    if error.errno not in (errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT, errno.EPROTONOSUPPORT):
                        raise  # In particular, do not mask an occupied port.
                else:
                    await listeners.enter_async_context(ipv6)
                    servers.append(ipv6)
            ready.set_result((asyncio.get_running_loop(), stopped, public_port))
            await stopped.wait()
            # Stop accepting, then end the open connections: since Python 3.12
            # wait_closed() (in aclose) returns only once they have all finished.
            for listener in servers:
                listener.close()
            pending = list(active)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            await listeners.aclose()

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
        yield ready.result()[2]
    finally:
        def stop_when_ready(result):
            if not result.exception():
                loop, stopped, _ = result.result()
                loop.call_soon_threadsafe(stopped.set)
        ready.add_done_callback(stop_when_ready)
        thread.join()
