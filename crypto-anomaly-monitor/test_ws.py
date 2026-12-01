import asyncio, json, sys
import websockets

async def test(url, args, seconds=12, label=""):
    try:
        async with websockets.connect(url, ping_interval=None) as ws:
            await ws.send(json.dumps({"op": "subscribe", "args": args}))
            got = 0
            try:
                while got < 4:
                    msg = await asyncio.wait_for(ws.recv(), timeout=seconds)
                    if msg == "ping":
                        await ws.send("pong"); continue
                    print(f"[{label}] {msg[:300]}")
                    got += 1
            except asyncio.TimeoutError:
                print(f"[{label}] TIMEOUT after {got} msgs")
    except Exception as e:
        print(f"[{label}] ERROR {type(e).__name__}: {e}")

async def main():
    await test("wss://ws.okx.com:8443/ws/v5/public",
               [{"channel": "tickers", "instId": "BTC-USDT-SWAP"}], label="public-tickers")
    await test("wss://ws.okx.com:8443/ws/v5/business",
               [{"channel": "candle1m", "instId": "BTC-USDT-SWAP"},
                {"channel": "liquidation-orders", "instType": "SWAP"}], label="business-candle+liq")

asyncio.run(main())
