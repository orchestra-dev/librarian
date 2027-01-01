from typing import final, override
lazy from socket import socket

from anyio import AsyncFile, CapacityLimiter
from mcp.server.mcpserver import MCPServer
from mcp.server.stdio import stdio_server
from std import effect
from std.result import raised
lazy from mcp.server import lowlevel


@effect.catching(OSError)
async def _served[T](
    protocol: lowlevel.Server[T],
    *,
    stdin: AsyncFile[str] | None,
    stdout: AsyncFile[str] | None,
) -> None:
    async with stdio_server(stdin=stdin, stdout=stdout) as (
        incoming,
        outgoing,
    ):
        await protocol.run(
            incoming, outgoing, protocol.create_initialization_options()
        )


@final
class Server(MCPServer):
    @override
    async def run_stdio_async(
        self,
        *,
        stdin: AsyncFile[str] | None = None,
        stdout: AsyncFile[str] | None = None,
    ) -> None:
        _ = raised(
            await _served(self._lowlevel_server, stdin=stdin, stdout=stdout)
        )


@effect.catching(OSError)
async def connected(server: Server, wire: socket) -> None:
    limit = CapacityLimiter(2)
    with (
        wire.makefile("r", encoding="utf-8", errors="replace") as reader,
        wire.makefile("w", encoding="utf-8") as writer,
    ):
        await server.run_stdio_async(
            stdin=AsyncFile(reader, limiter=limit),
            stdout=AsyncFile(writer, limiter=limit),
        )
