import asyncio
import socket
import struct

import aiohttp
import pytest
import uvicorn

from app.core.security import digest_secret
from app.crawling.browser import BrowserRuntime
from app.crawling.service import make_queue
from app.crawling.transport import SourceLimiter
from app.main import create_app

pytestmark = pytest.mark.integration


async def rfb_handshake(ws):
    buffer = bytearray()

    async def read(length):
        while len(buffer) < length:
            message = await asyncio.wait_for(ws.receive(), 10)
            assert message.type == aiohttp.WSMsgType.BINARY
            buffer.extend(message.data)
        result = bytes(buffer[:length])
        del buffer[:length]
        return result

    version = await read(12)
    assert version.startswith(b"RFB ")
    await ws.send_bytes(b"RFB 003.008\n")
    count = (await read(1))[0]
    assert 1 in await read(count)
    await ws.send_bytes(b"\x01")
    assert await read(4) == b"\x00" * 4
    await ws.send_bytes(b"\x01")
    info = await read(24)
    await read(struct.unpack(">I", info[20:24])[0])


async def test_real_same_browser_readonly_takeover_revocation(
    integration_resources, integration_client, browser_profile
):
    resource = integration_resources
    resource.settings.browser_profile_dir = browser_profile
    queue = make_queue(resource)
    await queue.enqueue("browser_login", {}, "vnc-test")
    lease = await queue.claim("vnc-owner")
    token = "isolated-browser-admin"
    await resource.redis.set(resource.prefix + "session:" + digest_secret(token), "admin", ex=60)
    integration_client.headers["Authorization"] = "Bearer " + token
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    server = uvicorn.Server(
        uvicorn.Config(create_app(supplied_resources=resource), log_level="error", access_log=False)
    )
    task = asyncio.create_task(server.serve(sockets=[listener]))
    try:
        for _ in range(100):
            if server.started:
                break
            await asyncio.sleep(0.05)
        assert server.started
        url = f"http://127.0.0.1:{listener.getsockname()[1]}/api/v1/admin/browser/jin10/ws"
        async with BrowserRuntime(
            resource, "jin10", SourceLimiter(resource.redis, resource.prefix, "jin10"), queue, lease
        ) as browser:
            await browser.start()
            await browser.page.set_content(
                '<input id="entry" style="width:400px;height:120px" autofocus>'
            )
            await browser.page.locator("#entry").focus()
            # 网络交由 Chromium 原生处理，页面 WebSocket 可直连本机测试服务。
            connected = asyncio.Event()

            async def observe_connection(reader, writer):
                connected.set()
                writer.close()
                await writer.wait_closed()

            async with await asyncio.start_server(observe_connection, "127.0.0.1", 0) as sink:
                port = sink.sockets[0].getsockname()[1]
                await asyncio.wait_for(
                    browser.page.evaluate(
                        """url => new Promise(resolve => {
                          const ws = new WebSocket(url);
                          ws.onclose = ws.onerror = () => resolve(true);
                        })""",
                        f"ws://127.0.0.1:{port}/",
                    ),
                    3,
                )
                assert connected.is_set()
            session_id = browser.session_id
            headers = {"Origin": "http://127.0.0.1:15041"}

            async def ticket(mode):
                response = await integration_client.post(
                    "/api/v1/admin/browser/jin10/ticket",
                    json={"session_id": session_id, "mode": mode},
                )
                assert response.status_code == 200
                return response.json()["data"]["ticket"]

            denied = await integration_client.post(
                "/api/v1/admin/browser/jin10/ticket",
                json={"session_id": session_id, "mode": "control"},
            )
            assert denied.status_code == 409
            async with aiohttp.ClientSession() as http:
                view_ticket = await ticket("view")
                async with http.ws_connect(
                    url, protocols=["newslens-vnc", view_ticket], headers=headers
                ) as view:
                    await rfb_handshake(view)
                    await view.send_bytes(struct.pack(">BBHI", 4, 1, 0, ord("a")))
                    await view.send_bytes(struct.pack(">BBHI", 4, 0, 0, ord("a")))
                    await asyncio.sleep(0.2)
                    assert await browser.page.locator("#entry").input_value() == ""
                    # 即便客户端自行发送按键，只读 VNC 服务也不执行。
                with pytest.raises(aiohttp.WSServerHandshakeError):
                    await http.ws_connect(
                        url, protocols=["newslens-vnc", view_ticket], headers=headers
                    )
                await queue.progress(lease, {}, waiting_human=True)
                await browser.start_vnc(control=True)
                browser.mode = "paused"
                await browser.publish()
                async with http.ws_connect(
                    url, protocols=["newslens-vnc", await ticket("control")], headers=headers
                ) as control:
                    await rfb_handshake(control)
                    await browser.page.locator("#entry").focus()
                    # 指针定位同一 Xvfb 浏览器窗口，然后发送真实 VNC 按键。
                    y = await browser.page.evaluate(
                        "() => window.screenY + window.outerHeight - window.innerHeight + 50"
                    )
                    await control.send_bytes(struct.pack(">BBHH", 5, 1, 50, int(y)))
                    await control.send_bytes(struct.pack(">BBHH", 5, 0, 50, int(y)))
                    await control.send_bytes(struct.pack(">BBHI", 4, 1, 0, ord("b")))
                    await control.send_bytes(struct.pack(">BBHI", 4, 0, 0, ord("b")))
                    for _ in range(20):
                        if await browser.page.locator("#entry").input_value() == "b":
                            break
                        await asyncio.sleep(0.1)
                    assert await browser.page.locator("#entry").input_value() == "b"
                    # 撤销管理员会话后，即使 TCP/VNC 仍存活，桥接也必须关闭。
                    await resource.redis.delete(resource.prefix + "session:" + digest_secret(token))
                    message = await asyncio.wait_for(control.receive(), 3)
                    assert message.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED)
            assert browser.mode == "paused"  # 断线绝不隐式恢复采集。
        assert await resource.redis.get(resource.prefix + "browser:jin10") is None
        assert browser_profile.exists()  # 运行时保留 Profile；测试 fixture 随后删除隔离副本。
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, 10)
        listener.close()
