"""Local TLS bridge for browsers that stall on the gate's client certificate request."""
import asyncio
import ssl
from pathlib import Path

CA = Path(__file__).resolve().parents[1] / "deploy" / "ca"


async def copy_stream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    while data := await reader.read(65536):
        writer.write(data)
        await writer.drain()


async def bridge(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    upstream = None
    try:
        context = ssl.create_default_context(cafile=str(CA / "root-ca.pem"))
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        source, upstream = await asyncio.wait_for(asyncio.open_connection(
            "127.0.0.1", 8443, ssl=context, server_hostname="localhost"), timeout=10)
        tasks = [asyncio.create_task(copy_stream(reader, upstream)),
                 asyncio.create_task(copy_stream(source, writer))]
        _, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    except (OSError, TimeoutError):
        pass
    finally:
        if upstream:
            upstream.close()
        writer.close()


async def main() -> None:
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(CA / "console.lg.localhost.pem", CA / "console.lg.localhost-key.pem")
    server = await asyncio.start_server(bridge, "127.0.0.1", 9443, ssl=tls)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
