import asyncio, json, os
import websockets
PROXY = os.environ.get("https_proxy")
async def main():
    async with websockets.connect("wss://ws.okx.com:443/ws/v5/public", ping_interval=None, open_timeout=10, proxy=PROXY) as ws:
        await ws.send(json.dumps({"op":"subscribe","args":[{"channel":"liquidation-orders","instType":"SWAP"}]}))
        for _ in range(3):
            try:
                msg = await asyncio.wait_for(ws.recv(), timeout=20)
                print(str(msg)[:300])
                if "subscribe" in str(msg): break
            except asyncio.TimeoutError:
                print("TIMEOUT"); break
asyncio.run(main())
