# -*- coding: utf-8 -*-
"""在 TTS 工作线程里调用 edge-tts，返回微软在线服务生成的 MP3。"""

import asyncio


def synthesize(text, voice, speed):
    import edge_tts

    async def audio():
        rate = f'{round((speed - 1) * 100):+d}%'
        communicate = edge_tts.Communicate(text, voice, rate=rate)
        data = bytearray()
        async for chunk in communicate.stream():
            if chunk['type'] == 'audio':
                data.extend(chunk['data'])
        return bytes(data)

    async def with_timeout():
        return await asyncio.wait_for(audio(), timeout=30)

    return asyncio.run(with_timeout())
