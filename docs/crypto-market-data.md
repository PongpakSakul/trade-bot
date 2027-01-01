# ข้อมูลตลาด Kraken สำหรับ Sleeve B

โมดูล `backend.providers.kraken` แยกจาก Replay และใช้ข้อมูลสาธารณะเพื่อประเมินก่อนจำลองเท่านั้น ไม่มีการส่งคำสั่ง ซื้อขายจริง wallet หรือ key ผู้เรียกสร้าง `httpx.AsyncClient` แล้วส่งให้ `Kraken(client)` เรียก `await rules('BTC/USDT')`, `await book('BTC/USDT')` และ `await book('USDT/USD')` ก่อนเรียก `preflight(rules, book, qty_microcoins, 'buy', fx=fx)` หรือ `'sell'` จำนวนเป็นหน่วยล้านส่วนของเหรียญ ผลเป็น Decimal และมีราคาเฉลี่ย ปริมาณเงิน สเปรด เวลา และธง depeg ค่า threshold เริ่มต้น 1% สามารถกำหนด `max_spread` และ `max_usd` เป็น Decimal ได้

รองรับ BTC, ETH, SOL คู่ USD หรือ USDT และ FX USDT/USD ใช้กฎออนไลน์ tick, lot, ขั้นต่ำจำนวนและมูลค่า ไม่ปัดตัวเลขให้ผ่าน ตรวจสภาพคล่องครบจำนวนและแปลง USDT ด้วยฝั่ง ask เมื่อซื้อและ bid เมื่อขาย รวมระดับราคาที่ใช้จริง ข้อมูลอันดับต้นและระดับที่ใช้ต้องอายุไม่เกิน 5 วินาที ณ เวลาเรียก ใช้เวลา Unix วินาทีของ Kraken อย่างระมัดระวังเป็นต้นวินาที และเวลารับเป็น UTC มิลลิวินาที ข้อมูลผิดรูป เก่า ซ้ำ เวลาเดินถอยหลัง API error หรือ rate limit ทำให้เกิด `MarketDataError` ไม่มี fallback จากข้อมูลเก่า HTTP 429 ใช้ Retry-After และ Kraken rate limit ใช้ cooldown 60 วินาที

ข้อมูลนี้เป็น snapshot ไม่รับประกันราคา fill ไม่มีค่าธรรมเนียมหรือ slippage เพิ่ม ไม่มี Risk Engine หรือการเชื่อมเข้าพอร์ต การผ่าน preflight ไม่ใช่การอนุมัติเทรดหรือ forward test และยังต้องตรวจ Risk v2.0 แยกต่างหาก

อ้างอิง [AssetPairs](https://docs.kraken.com/api-reference/market-data/get-tradable-asset-pairs) และ [Depth](https://docs.kraken.com/api-reference/market-data/get-order-book)

ตัวอย่างการเรียก (ต้องมีเครือข่ายสำหรับการใช้งานจริง; ชุดทดสอบใช้ MockTransport เท่านั้น):

```python
import asyncio
from decimal import Decimal
import httpx
from backend.providers.kraken import Kraken

async def main():
    async with httpx.AsyncClient() as client:
        market = Kraken(client)
        rules = await market.rules('BTC/USDT')
        book = await market.book('BTC/USDT')
        fx = await market.book('USDT/USD')
        result = market.preflight(rules, book, 1000, 'buy', fx=fx,
                                  max_spread=Decimal('100'), max_usd=Decimal('100'))
        print(result)

asyncio.run(main())
```

ต้องใช้วัตถุ rules และ book ล่าสุดที่ตรวจผ่านจาก instance เดียวกัน การดึงซ้ำหรือผิดพลาดทำให้ข้อมูลที่เกี่ยวข้องใช้ซ้ำไม่ได้ และการตอบผิดพลาดของ API ทำให้ข้อมูลทั้งหมดหมดสิทธิ์ใช้งาน ต้องดึงใหม่ การแจ้ง depeg ใช้ราคาเฉลี่ย FX ของจำนวนที่แปลงจริง โดยเตือนเมื่อเบี่ยงเบนมากกว่า threshold

ผล `fx_rate` คือราคาเฉลี่ย USD ต่อ USDT ที่ใช้ประเมินมูลค่าเท่านั้น ไม่ได้จำลองการแลกเงินหรือหักยอดเงิน ผลระบุคู่ ฝั่ง เวลาได้รับกฎ และเวลาเก่าสุดของระดับที่ใช้จริง คำขอภายใน instance เดียวกันถูกจัดลำดับเพื่อไม่ให้ผลเก่าทับผลใหม่

แต่ละ instance จำเวลาล่าสุดของแต่ละราคาทั้งสองฝั่งเฉพาะเวลาที่มีอายุไม่เกิน 5 วินาที ณ เวลารับ แม้ระดับราคาหายแล้วกลับมาภายในช่วงดังกล่าว จะปฏิเสธเวลาถอยหลัง และจำ snapshot ภายใน 5 วินาทีเพื่อปฏิเสธข้อมูลเก่าที่วนกลับมา ระดับลึกที่เวลาเดิมยังอยู่ได้ แต่หากต้องใช้จะตรวจอายุ ณ เวลาประเมิน
