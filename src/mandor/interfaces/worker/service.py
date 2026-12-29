import asyncio
import signal

from mandor.composition.container import Container


async def serve(container: Container) -> None:
    """Run the worker until SIGINT or SIGTERM, then stop its agent and return."""
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for number in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(number, stop.set)
    async with container.worker() as worker:
        await worker.run(stop)
