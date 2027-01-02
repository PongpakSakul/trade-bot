# การทดลอง Spot B แบบสั่งรอบด้วยมือ

Step 9D เป็น paper replay เท่านั้น ไม่มี wallet, key หรือคำสั่งซื้อขายจริง ไม่มีงานเบื้องหลังหรือการเชื่อม Kraken เมื่อเริ่มแอป ผู้เรียกสร้าง `Kraken` ด้วย `httpx.AsyncClient` แล้วเรียก `await backend.services.spot_market.cycle(db, market, trial, cycle_id, pair, action, ...)` โดย `db` ต้องอยู่ใน transaction ที่ผู้เรียก commit หรือ rollback เอง เก็บ transaction สั้นและห้ามใช้ฐานจริงสำหรับการทดสอบ `cycle_id` ต้องไม่ซ้ำใน trial; ส่งคำขอเดิมซ้ำจะคืนผลเดิมโดยไม่เรียกเครือข่าย คำขอต่างกันใช้ ID เดิมไม่ได้

รองรับคู่ BTC, ETH, SOL กับ USD หรือ USDT โดยแต่ละ symbol ผูกกับคู่แรกตลอด trial `action` เป็น `quote`, `submit`, `fill`, `exit` หรือ `monitor` สำหรับ `quote` และ `submit` ส่ง `qty` เป็น microcoin; `submit`, `fill`, `exit` ส่ง `order_id` การเปิดต้อง submit ก่อนแล้วจึง fill ในรอบถัดไปเมื่อราคาตลาดหลังตัดสินใจอย่างน้อย 250 ms; การปิดต้องมีสัญญาณออกและใช้ข้อมูลหลังสัญญาณอย่างน้อย 250 ms แต่ละรอบส่งผลผ่าน Risk v2.0 และ journal เดิม ไม่มีการข้ามกฎ ราคาซื้อและขายคำนวณจาก VWAP รวม FX ฝั่ง ask/bid แล้วปัดเป็นเซนต์ในทิศเสียเปรียบ จำกัดจำนวนตามความลึกที่ตรวจจริง การประเมินซื้อไม่ผ่านไม่ควรทำให้ขัดขวางการขายที่ประเมินได้

ข้อผิดพลาดจากตลาดทำให้ราคาที่แคชหมดสิทธิ์และบันทึกผลปฏิเสธ; การประเมินสถานะและการเปิดเพิ่มหยุดเมื่อราคาไม่พอ การเรียก `monitor` ยังติดตามกำหนดออกได้ระหว่างพักหรือข้อมูลขาด การออกต้องรอข้อมูลขายที่สดและผ่านกฎ ข้อมูล Kraken เป็น snapshot ไม่รับประกันราคาจริง ไม่ได้จำลองการแลก USDT จริง ค่าใช้จ่ายจำลองเป็นค่าของ Replay ดูรายละเอียดการตรวจ market data ใน [crypto-market-data.md](crypto-market-data.md)

`GET /api/spot` อ่าน trial `spot-9d` แยกจากพอร์ตเก่า ตรวจ replay ทั้งชุดใน transaction read-only และแสดงหน่วย 10^-10 USD, microcoin และเวลา UTC milliseconds เมื่อข้อมูลประเมินเก่า NAV จะไม่ทราบ หน้าเว็บยังตรวจอายุอีกครั้ง หากไม่มี PostgreSQL, trial หรือ journal ตรวจไม่ผ่านจะตอบ 503 ไม่สร้างบัญชีหรือเปิด SQLite อัตโนมัติ ไม่มี API ที่สั่งรอบหรือเขียนข้อมูล

ผล mock และ snapshot ไม่ใช่หลักฐาน forward test หรือการอนุญาตเทรดจริง ยังต้องตรวจ PostgreSQL concurrency และเส้นทางล้มเหลวใน Step 9E

ตัวอย่าง API ภายในสำหรับการทดลองด้วยตนเอง (ผู้ใช้รับผิดชอบการจัดการ connection และ transaction):

```python
import httpx
from backend.providers.kraken import Kraken
from backend.services.spot_market import cycle

async def manual_snapshot(db):
    # db เป็น connection ใน transaction ที่ผู้เรียกเลือกไว้อย่างชัดเจน
    # ผู้เรียก commit เมื่อสำเร็จ หรือ rollback เมื่อเกิด exception
    async with httpx.AsyncClient() as client:
        market = Kraken(client)
        return await cycle(db, market, 'spot-9d', 'unique-cycle-001',
                           'BTC/USD', 'quote', qty=100000)
```

ID ของแต่ละรอบผูกคำขอและผลกับรายการ journal ที่ตรวจ replay; ห้ามแก้ตาราง cache, คู่ที่ผูก หรือ journal ด้วยมือ การแก้หรือการหายไปทำให้รอบใหม่หยุด ต้อง rollback เมื่อเกิด exception และใช้ ID ใหม่สำหรับรอบใหม่ เวลาเหตุการณ์ที่ส่งเข้า Replay ใช้เวลาที่เก่าสุดของระดับตลาดและ FX ที่ใช้ จึงไม่จับคู่เมื่อ FX ยังไม่ใหม่พอ ราคาสำหรับสถานะที่มีอยู่ต้องประเมินตามจำนวนทั้งสถานะ

ก่อน submit หรือ fill คู่ USDT ใหม่ ระบบดึงกฎและความลึกฝั่งขายใหม่ของสถานะ USDT ที่ถือทุกตัว แล้วประเมินเต็มจำนวนด้วย FX snapshot เดียวกัน หากข้อมูลใช้ไม่ได้หรือเกิดสัญญาณออก จะไม่เปิดเพิ่ม ส่วนการดูราคาหรือพยายามขายคู่ USDT อื่นจะล้างราคาประเมินเดิมอย่างระมัดระวัง เพราะ VWAP FX ขึ้นกับปริมาณ ต้องรีเฟรชสถานะที่ถือก่อนเปิดเพิ่ม การติดตามและพยายามขายยังทำได้
