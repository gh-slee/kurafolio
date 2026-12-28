"""Forward TCP bytes to the loopback-only V2 API in this network namespace."""

import asyncio

LISTEN = ("0.0.0.0", 8080)
DESTINATION = ("127.0.0.1", 8081)
CONNECTION_LIMIT = 64
IDLE_SECONDS = 120


async def relay(client, reply):
    if relay.active >= CONNECTION_LIMIT:
        reply.close()
        return
    relay.active += 1
    upstream = None
    try:
        reader, upstream = await asyncio.wait_for(asyncio.open_connection(*DESTINATION), timeout=5)
        loop = asyncio.get_running_loop()
        async with asyncio.timeout(IDLE_SECONDS) as idle:
            async def copy(source, destination):
                while chunk := await source.read(65536):
                    idle.reschedule(loop.time() + IDLE_SECONDS)
                    destination.write(chunk)
                    await destination.drain()
                    idle.reschedule(loop.time() + IDLE_SECONDS)
                destination.write_eof()

            left = asyncio.create_task(copy(client, upstream))
            right = asyncio.create_task(copy(reader, reply))
            try:
                await asyncio.gather(left, right)
            finally:
                left.cancel()
                right.cancel()
                await asyncio.gather(left, right, return_exceptions=True)
    except (TimeoutError, OSError):
        pass
    finally:
        if upstream is not None:
            upstream.close()
        reply.close()
        relay.active -= 1


relay.active = 0


async def main():
    async with await asyncio.start_server(relay, *LISTEN) as server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
