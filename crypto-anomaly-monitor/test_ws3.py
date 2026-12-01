import asyncio, json, os
import websockets

PROXY = os.environ.get("https_proxy")

async def test(url, args, label, seconds=15):
    try:
        async with websockets.connect(url, ping_interval=None, open_timeout=10, proxy=PROXY) as ws:
            await ws.send(json.dumps({"op": "subscribe", "args": args}))
            got = 0
            try:
                while got < 5:
                    msg = await asyncio.wait_for(ws.recv(), timeout=seconds)
                    if msg == "ping":
                        await ws.send("pong"); continue
                    print(f"[{label}] {str(msg)[:260]}")
                    got += 1
            except asyncio.TimeoutError:
                print(f"[{label}] TIMEOUT after {got} msgs (ok if liq channel is quiet)")
    except Exception as e:
        print(f"[{label}] FAIL {type(e).__name__}: {str(e)[:150]}")

async def main():
    await test("wss://ws.okx.com:443/ws/v5/public",
               [{"channel": "tickers", "instId": "BTC-USDT-SWAP"}], label="pub443-tickers")
    await test("wss://ws.okx.com:443/ws/v5/business",
               [{"channel": "candle1m", "instId": "BTC-USDT-SWAP"},
                {"channel": "liquidation-orders", "instType": "SWAP"}], label="biz443-candle+liq")

asyncio.run(main())
