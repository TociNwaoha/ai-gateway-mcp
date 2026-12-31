"""An agent's side of "make a video of me saying this", with the official MCP client.

Start the server (see the README), then: pip install mcp && python examples/talking_video.py
"""

import asyncio
import base64
import re
import secrets

import httpx2 as httpx  # comes with mcp
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

SERVER = "http://localhost:8000"


def new_key() -> str:
    """Sign up in a 'browser' and make a key that can spend at most $1 a day."""
    web = httpx.Client(base_url=SERVER, headers={"x-app": "1"})
    me = {"email": f"{secrets.token_hex(4)}@example.com", "password": secrets.token_urlsafe(12)}
    web.post("/api/signup", json=me).raise_for_status()
    return web.post("/api/keys", json={"name": "demo", "daily_limit_usd": 1}).json()["key"]


async def main():
    headers = {"Authorization": "Bearer " + new_key()}
    async with (
        httpx.AsyncClient(headers=headers) as http,
        streamable_http_client(SERVER + "/v1/mcp", http_client=http) as streams,
        ClientSession(streams[0], streams[1]) as agent,
    ):
        await agent.initialize()

        async def use(tool, **args):
            result = await agent.call_tool(tool, args)
            print(f"\n> {tool}\n{result.content[-1].text}")
            return result

        def found(pattern, result):
            return re.search(pattern, result.content[-1].text)[1]

        picture = await use("make_image", prompt="a friendly person")
        link = found(r'"(http\S+/upload\S+)"', await use("get_upload_link"))
        photo = httpx.post(link, content=base64.b64decode(picture.content[0].data)).json()["id"]

        video = {"image": photo, "text": "Hi, I'm Sam. Here's what we changed this week, and why it matters to you."}
        await use("make_avatar", **video)  # answers with the price and the permission sentence
        # A real agent stops here and asks. This script plays the user who says yes to both.
        job = found(r"(job_\w+)", await use("make_avatar", **video, approved_usd=0.50, user_confirmed=True))
        await asyncio.sleep(3)
        await use("check_job", id=job)


asyncio.run(main())
