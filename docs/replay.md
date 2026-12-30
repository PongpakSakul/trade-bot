# Historical replay (Step 7A)

ระบบนี้เป็นงานวิจัยออฟไลน์และ paper trading เท่านั้น ไม่เชื่อมบัญชีหรือส่งคำสั่งจริง Scanner เริ่มเก็บข้อมูลนำเข้าที่จำเป็นก่อนคัดเลือกตั้งแต่ติดตั้งรุ่นนี้ รายการเดิมและรอบที่ล้มเหลวก่อนเก็บข้อมูลแสดงเป็น `gap` ไม่สามารถสร้างข้อมูลย้อนหลังได้ แหล่งข้อมูลที่ล้มเหลวแสดง `partial` แม้ผลคัดเลือกที่มีจะตรงกัน ข้อมูลไม่ครอบคลุมทุกสินทรัพย์และไม่ใช่หลักฐานผลตอบแทนหรือ backtest

ตาราง `scan_inputs` เก็บพร้อม snapshot ในธุรกรรมเดียว บันทึกเวอร์ชันรูปแบบและเวอร์ชันกฎคัดกรองแยกกัน เวลารับข้อมูล เวลา UTC ที่ตัดสินใจ แหล่งข้อมูล ข้อผิดพลาด seed=0 และฟิลด์สาธารณะที่ใช้คัดเลือก รวมรายการซ้ำและรายการที่ถูกปฏิเสธ เวลาของเหตุการณ์ราคาจากแหล่งนี้ไม่ทราบจึงเป็น `null`; `pairCreatedAt` เป็นเวลาสร้างคู่ ไม่ใช่เวลาราคา hash ใช้ตรวจความเสียหายโดยบังเอิญ ไม่ใช่ลายเซ็นยืนยันแหล่งที่มา และไม่สามารถพิสูจน์ว่าไม่มีการลบทั้งแถว

ตัวอย่าง export แบบจำกัดช่วงและจำนวนจากฐานที่ตั้งค่าไว้ โดยรันจากรากโปรเจกต์ เปลี่ยนเวลา UTC milliseconds ให้ตรงช่วงที่ต้องการ และเลือกไฟล์ปลายทางชั่วคราว:

```sh
history_file=$(mktemp /tmp/sentinel-history.XXXXXX)
.venv/bin/python - <<'PY' > "$history_file"
import json
from backend.database.repositories import export_history
for record in export_history(0, 2000000000000, 1000):
    print(json.dumps(record, allow_nan=False))
PY
.venv/bin/python -m backend.replay scans "$history_file"
```

Export อ่านอย่างเดียว เรียงตามเวลาและจำกัดสูงสุด 10,000 แถวต่อครั้ง หากถึง limit ให้แบ่งช่วงต่อโดยเริ่มหลัง timestamp สุดท้าย การ replay ตรวจรุ่น ลำดับ เวลารับ hash และคำนวณผลคัดเลือกใหม่เทียบ snapshot แล้วรายงาน `match`, `partial`, หรือ `gap` ไม่มีการเรียกเครือข่ายหรือฐานข้อมูลระหว่าง replay หากผิดรูปแบบหรือผลไม่ตรงจะคืนรหัสออก 1

สำหรับ A ใช้ไฟล์ JSONL สังเคราะห์หนึ่ง cycle ต่อบรรทัด รูปแบบ `{"order_id":"cycle-1","now":1760000000000,"quotes":{}}` และรัน `.venv/bin/python -m backend.replay cycles /tmp/cycles.jsonl` ฟิลด์ quote ตรงกับ `backend.trading.cycles.Quote`; `signal` และ `review` เป็นฟิลด์ทางเลือก ระบบใช้ `Book.advance` และ Risk v2.0 เดิม ตรวจเวลาราคาและ order ID ซ้ำ เหตุการณ์ fill แสดง decision/event/received/match และยอดเป็นหน่วยภายใน ledger การไม่มี quote ที่ใช้ได้ไม่สร้าง fill ขึ้นเอง ปฏิทินและข้อจำกัดการจำลองยังเป็นไปตามโค้ดเดิม ผลนี้ไม่ใช่ backtester เต็มรูปแบบ

สร้างตัวอย่าง A สังเคราะห์จาก scenario ของโปรเจกต์และเล่นซ้ำโดยไม่ใช้เครือข่าย:

```sh
cycle_file=$(mktemp /tmp/sentinel-cycles.XXXXXX)
.venv/bin/python - <<'PY' > "$cycle_file"
import json
from dataclasses import asdict
from backend.trading.risk_demo import scenario
for cycle in scenario():
    print(json.dumps(asdict(cycle)))
PY
.venv/bin/python -m backend.replay cycles "$cycle_file"
```

ผลแต่ละรอบระบุ order ID เวอร์ชัน Risk นโยบายออก equity และยอด ไฟล์ว่างไม่ถือว่าผ่านการ replay
