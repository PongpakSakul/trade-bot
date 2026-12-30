# Step 8A: Failure & Recovery (Paper Trading)

ทดสอบออฟไลน์ด้วยข้อมูลสังเคราะห์ ฐาน SQLite ใน `tmp_path` และ HTTP จำลอง ไม่มีคำสั่งซื้อขายจริง

| เหตุการณ์ | หลักฐานในชุดทดสอบ |
| --- | --- |
| ขัดข้องระหว่างเพิ่ม journal และอัปเดตบัญชี | rollback แล้วเปิดฐานใหม่ ตรวจยอดเดิมและ retry สำเร็จ รวม SELL cycle; จำลองโปรเซสหยุดทันทีทั้งก่อน UPDATE และหลัง commit โดยไม่เรียก rollback |
| commit สำเร็จแต่ไม่ได้รับคำตอบ | เปิดฐานใหม่ ส่งรายการเดิมซ้ำโดยไม่นับเพิ่ม และปฏิเสธ ID เดิมที่ข้อมูลต่างกัน; A/D แยกจากบัญชีอื่น |
| balance, snapshot, sequence หรือ JSON ผิด | ปฏิเสธการ restore; rollback แล้วอ่านได้ รวมชนิดตัวเลข/boolean และ key ซ้ำ; JSON รูปแบบและลำดับ key ต่างกันยังใช้ได้ |
| รีสตาร์ตระหว่างรอซื้อและ stop gap | รักษา pending/exit; ราคา halt, ปริมาณไม่พอ, stale หรือไม่มีราคา บล็อกการเปิดเพิ่ม; ราคาที่ใช้ได้ภายหลังปิดพร้อมค่าธรรมเนียมและ slippage โดยไม่ซ้ำ |
| ข้อจำกัดความเสี่ยง | รักษา cooldown สามครั้งถึงเวลาหมดพอดี, daily stop จนข้ามวัน UTC, drawdown lock และบันทึก review; ปิดสถานะระหว่าง daily stop |
| บริการภายนอกและพอร์ต | HTTP จำลองล่มแล้วกลับมา ตรวจ cache หุ้นและ scanner; portfolio และ paper ตอบ 503 เมื่อฐานล่มหรือข้อมูลเสียและกลับมาได้ โดย scans ยังตอบได้ |

รันจากรากโปรเจกต์:

```sh
.venv/bin/python -m pytest -q backend/tests/test_failure_recovery.py
.venv/bin/python -m pytest -q
```

Adapter แปลง placeholder และตัด `FOR UPDATE` เพื่อใช้ SQLite จริง จึงตรวจ atomicity และความคงอยู่ภายในการทดสอบได้ แต่ไม่ยืนยัน locking, isolation, concurrent writers หรือพฤติกรรม PostgreSQL จริง การจำลอง network ไม่พิสูจน์ความพร้อมและคุณภาพข้อมูลจากผู้ให้บริการจริง ชุดนี้ไม่ใช่หลักฐาน forward test และไม่อนุญาตการเทรดเงินจริง
