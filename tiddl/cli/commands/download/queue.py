"""Bound resource discovery so pending metadata cannot starve audio I/O."""
import asyncio


async def run_resource_queue(resources, handle, concurrency):
    pending = iter(resources)

    async def worker():
        for resource in pending:
            await handle(resource)
            # Let audio sockets and progress updates run even after a cached skip.
            await asyncio.sleep(0)

    workers = [asyncio.create_task(worker()) for _ in range(max(1, concurrency))]
    try:
        await asyncio.gather(*workers)
    finally:
        for task in workers:
            task.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
