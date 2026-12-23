"""Call a tool on the running MCP server: python -m app.mcp.try_tool [name] [json arguments]"""

import asyncio
import json
import sys

from app.config import McpClientSettings
from app.mcp.client import connect


async def _run(arguments: list[str]) -> int:
    async with connect(McpClientSettings()) as client:
        if not arguments:
            for tool in (await client.list_tools()).tools:
                print(f"{tool.name}: {(tool.description or '').splitlines()[0]}")
            return 0
        tool_arguments = json.loads(arguments[1]) if len(arguments) > 1 else {}
        result = await client.call_tool(arguments[0], tool_arguments)
        if result.is_error:
            print("Error:", *(getattr(block, "text", "") for block in result.content))
            return 1
        print(json.dumps(result.structured_content, indent=2, ensure_ascii=False))
        return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(_run(sys.argv[1:])))
