import asyncio, json, os
import websockets

PROXY = os.environ.get("https_proxy")

async def test(url, label, use_proxy):
    try:
        kw = {}
        if use_proxy:
            kw["proxy"] = PROXY
        async with websockets.connect(url, ping_interval=None, open_timeout=10, **kw) as ws:
            if "okx" in url:
                await ws.send(json.dumps({"op": "subscribe", "args": [{"channel": "tickers", "instId": "BTC-USDT-SWAP"}]}))
            msg = await asyncio.wait_for(ws.recv(), timeout=10)
            print(f"[{label}] OK: {str(msg)[:200]}")
    except Exception as e:
        print(f"[{label}] FAIL {type(e).__name__}: {str(e)[:150]}")

async def main():
    await test("wss://ws.okx.com:8443/ws/v5/public", "okx8443-proxy", True)
    await test("wss://wsaws.okx.com:8443/ws/v5/public", "okxaws-proxy", True)
    await test("wss://www.bitmex.com/realtime", "bitmex-proxy", True)
    await test("wss://ws-feed.exchange.coinbase.com", "coinbase-proxy", True)
    await test("wss://api.hyperliquid.xyz/ws", "hyperliquid-proxy", True)

asyncio.run(main())
