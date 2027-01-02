# แผนงานและสถานะ Sentinel

อ่านไฟล์นี้ก่อนเริ่มทุกแชตของโปรเจกต์ แล้วอ่าน [AGENTS.md](AGENTS.md), [README.md](README.md), [plan.md](plan.md) และ [HANDOFF.md](HANDOFF.md) ตามงาน ก่อนรวมการอัปเดตให้อ่านไฟล์นี้ซ้ำเพื่อรักษาผลจากแชตอื่น เมื่อจบทุกแชตที่ทำงานโปรเจกต์ ให้อัปเดตสถานะ หลักฐาน อุปสรรค และงานถัดไปที่นี่ตามผลจริง โดยรักษาประวัติไว้ `plan.md` เป็นรายละเอียดและเกณฑ์ตรวจรับ ส่วนไฟล์นี้เป็นจุดกลางของสถานะปัจจุบัน

ทุกระยะเป็น Paper Trading เท่านั้น ห้ามเชื่อมกระเป๋า เก็บ Private Key สร้าง เซ็น หรือส่งธุรกรรมจริง หรือสลับเป็นเงินจริงอัตโนมัติ AI เปลี่ยนหรือข้าม Risk Engine ไม่ได้

Phase หรือระยะคือกลุ่มเป้าหมายใหญ่ ส่วน Step คือขั้นพัฒนาภายในระยะ A1–A4, B1–B4 และ C1–C4 เป็นรหัสกลยุทธ์วิจัย 12 รุ่น ไม่ใช่ Step หรือ Phase และ D เป็นพอร์ตอ้างอิง S&P 500 Buy & Hold แยกจาก 12 รุ่น

## สถานะปัจจุบัน

**DOC-01 · แชท Codex จัดทำแผนกลาง** ปิดงานแล้ว ตรวจเอกสาร `ROADMAP.md`, `AGENTS.md`, `plan.md` และ `HANDOFF.md` งานนี้ไม่จอง Step 9D

| งาน | สถานะและหลักฐาน | สิ่งที่ยังต้องตรวจ |
|---|---|---|
| Phase 1 หุ้น A และ D | audit ออฟไลน์รายงาน `offline_ready: true` และ `forward_test_authorized: false` ดู [รายงาน](docs/phase1-audit.md) | PostgreSQL, live feed และหลักฐานวิจัยยังไม่ยืนยัน เกณฑ์ Phase 1 ใน [plan.md](plan.md) และ [HANDOFF.md](HANDOFF.md) ยังไม่ปิด |
| Phase 2 B Step 9A Crypto Spot Foundation | commit e96d95c ดู [รายละเอียด](docs/crypto-spot.md) | ยังไม่ถือว่าผ่านเกณฑ์ Phase 2 ทั้งหมด |
| Phase 2 B Step 9B Crypto Market Data & Exchange Rules | ทำในเครื่องและทดสอบแบบ mock เท่านั้น commit e96d95c ดู [รายละเอียด](docs/crypto-market-data.md) | การเชื่อมข้อมูลจริงและการตรวจครบเส้นทางยังค้าง |
| Phase 2 B Step 9C Crypto Journal & Recovery | commit e96d95c ผู้ตรวจทั้งสอง PASS มี 17 tests ใหม่บน SQLite ดู [รายละเอียด](docs/crypto-journal.md) | PostgreSQL row locking และ concurrency รวมทั้งประสิทธิภาพ full replay ยังไม่ยืนยัน |
| Phase 2 B Step 9D Market Data Integration & Dashboard | เสร็จในเครื่อง · Codex Main B9D-e96d95c · ผู้ตรวจทั้งสอง PASS รวมใน commit B-COMMIT-0102 [คู่มือ](docs/spot-integration.md) | เชื่อม Kraken แบบอ่านอย่างเดียว ผ่าน Risk v2.0 ไปยังการจับคู่ spot จำลอง Journal และ Dashboard หน่วย USD โดยข้อมูล stale ต้องหยุดเปิดสถานะใหม่ |
| Phase 2 B Step 9E Crypto End-to-End & Failure Tests | ปิด B9E-0102 · Codex Main · ผ่านออฟไลน์ทั้งสองฝ่าย รวมใน commit B-COMMIT-0102 [หลักฐาน](docs/spot-e2e.md) | ยังไม่ยืนยัน Kraken จริง PostgreSQL concurrency และต้นทุน replay |
| Phase 2 C Memecoin foundations | งานถัดไป ยังไม่มีผู้รับผิดชอบ | ตรวจแหล่งข้อมูล สิทธิ์และเส้นทางขายกลับตามเกณฑ์ในแผน |
| Phase 3 AI, Phase 4 Strategy Lab, Phase 5 Forward Testing | ยังไม่ผ่าน | ทำวิจัยและตรวจหลักฐานตามเกณฑ์แต่ละระยะก่อนเริ่ม forward 90 วัน |

ผล `266 passed` เป็น snapshot ชุดทดสอบ ณ Step 9B ที่รวมไฟล์ยังไม่ติดตาม ไม่ใช่ผลยืนยัน 9C ผลล่าสุดที่ Main รัน `env -u DATABASE_URL .venv/bin/python -B -m pytest -q -p no:cacheprovider` ได้ `283 passed` คำสั่งและขอบเขตการตรวจ Phase 1 อยู่ใน [HANDOFF.md](HANDOFF.md) ต้องบันทึกผลใหม่เมื่อรันจริง การตรวจ preflight ไม่อนุมัติการเทรดหรือ forward test

ทำฐาน C แล้วจึงดำเนินงานวิจัยตามเกณฑ์ในแผน งานตรวจ Phase 1 ที่ยังขาดติดตามแยกได้ สมมติฐาน Nekt0 และ Nightweave ยังไม่ยืนยัน โดย Nightweave ทดลองเป็น Risk v2.1 แยกจาก v2.0 และ B4 อยู่ Phase 4 ห้ามเริ่ม forward อัตโนมัติ

## บันทึกการเปลี่ยนแปลง

- 2027-01-02 · B-COMMIT-0102 · Codex Main รวมงาน 9D–9E ที่ผ่านผู้ตรวจทั้งสองไว้ใน commit เดียวบน main ยังไม่ push ตรวจซ้ำ pytest ผ่าน 316 รายการ, node --test tests/spot.test.mjs และ npm run build ผ่าน ข้อจำกัดการทดสอบออฟไลน์ยังคงเดิม งานถัดไปฐาน C ยังไม่มีผู้รับผิดชอบ

- 2027-01-02 · B9E-0102 · Codex Main ปิด Step 9E ออฟไลน์ AGY Reviewer และ Risk & QA ผ่านรุ่นเดียวกัน 316 passed รวม 16 กรณีใหม่ รหัส 9D สงวนตามคู่มือ งาน 9D และ 9E ยังไม่ commit งานถัดไปฐานพอร์ต C ยังไม่มีผู้รับผิดชอบ

- 2027-01-02 · B9E-0102 · Codex Main · [Step 9E](docs/spot-e2e.md) [ชุดทดสอบ](backend/tests/test_spot_e2e.py) แก้ GET ให้ตรวจ metadata และรักษา 9C เดิม Main รัน env -u DATABASE_URL .venv/bin/python -B -m pytest -q -p no:cacheprovider ผ่าน 316 รายการ รวม 16 กรณีใหม่ HTTP จำลอง SQLite ชั่วคราวและการหยุดโปรเซสจริง git diff --check ผ่าน ยังไม่ยืนยัน Kraken จริง PostgreSQL concurrency ประสิทธิภาพและเบราว์เซอร์ รอตรวจทั้งสองฝ่ายก่อนฐาน C

- 2027-01-02 · B9E-0102 · Codex Main · พบ GET ยังอ่านผลได้เมื่อข้อมูลอ้างอิงรอบ 9D เสีย ขยายขอบเขตตรวจ metadata ก่อนส่ง snapshot รักษาบัญชี 9C เดิม

- 2027-01-01 · B9D-e96d95c · Codex Main ปิด Step 9D ในเครื่อง AGY ทั้งสองส่วนและ Risk & QA ผ่านรุ่นเดียวกัน ผลล่าสุด env -u DATABASE_URL .venv/bin/python -B -m pytest -q -p no:cacheprovider ผ่าน 300 รายการ รวม [17 กรณีใหม่](backend/tests/test_spot_market.py) เว็บ build, Node UI, render จำลองและ git diff --check ผ่าน รอบจำลองแบบสั่งเองเท่านั้น ข้อจำกัดเดิมเรื่อง Kraken จริง PostgreSQL เบราว์เซอร์และต้นทุน replay ยังคงอยู่ งานถัดไป 9E ยังไม่มีผู้รับผิดชอบ

- 2027-01-01 · B9D-e96d95c · Codex Main · แก้การฟื้นตัวในวินาทีเดียวกันหลังตลาดขาดช่วงและการอัปเดต FX ตรวจเงื่อนไขก่อนผูกคู่ และแสดง Partial เมื่อราคาไม่ครบ Main ตรวจ pytest 300 ผ่าน ทดสอบ Node, render จำลอง และ build ผ่าน รอตรวจซ้ำ

- 2027-01-01 · B9D-e96d95c · Codex Main · แก้ตามผลตรวจรอบแรกเรื่อง exit เมื่อเห็น stop ครั้งแรก การซื้อเหรียญที่ถืออยู่ การแสดง Risk และ FX หลายคู่ Main รัน pytest แบบเดิมผ่าน 297 รายการ ทดสอบ Node และ build ผ่าน ตรวจ render ด้วยข้อมูลจำลองทั้งราคาสดและหมดอายุ ภาวะล็อก และ API ล่ม รอตรวจซ้ำ

- 2027-01-01 · B9D-e96d95c · Codex Main · commit e96d95c รวมงานถึง 9C และเอกสารแล้ว ยังไม่ push รอบ 9D กำลังตรวจ [บริการ](backend/services/spot_market.py) → Journal → GET /api/spot และหน้า B [คู่มือ](docs/spot-integration.md) ผล Main 293 passed (pytest จำลอง HTTP และ SQLite ชั่วคราว) เว็บ npm run build และ node --test tests/spot.test.mjs ผ่าน ยังไม่ยืนยัน Kraken จริง PostgreSQL การใช้งานผ่านเบราว์เซอร์ และต้นทุน replay เต็มเมื่ออ่านทุก 3 วินาที รอตรวจทั้งสองฝ่ายก่อน 9E

- 2027-01-01 · DOC-01 · Codex Main จัดทำแผนกลางและกติกาส่งต่องานข้ามแชทในเอกสารทั้งสี่ไฟล์ ตรวจลิงก์และ `git diff --check` ผ่าน ชุดทดสอบ 283 รายการผ่าน AGY Reviewer และ Codex Risk & QA ให้ PASS ทั้งคู่ ปิด DOC-01 โดยยังไม่ได้ commit เอกสาร งานถัดไปคือ 9D

- ตั้งต้นสถานะจากผลส่งต่อของแชตโครงการ โดยแยก audit ออฟไลน์และ mock ออกจากหลักฐานที่ยังขาด
- 2027-01-01 ซิงก์ผล 9C จากแชตเจ้าของ ผู้ตรวจทั้งสอง PASS เพิ่ม 17 tests SQLite และ Main รันทดสอบซ้ำได้ 283 passed ยังไม่ยืนยัน PostgreSQL row locking, concurrency และประสิทธิภาพ full replay งานถัดไป 9D ยังไม่มีผู้รับผิดชอบ

เมื่อจบงานเพิ่มรายการใหม่ โดยระบุวันที่และรายละเอียดตามผลจริง

```text
วันที่และงาน
ผลและหลักฐาน รวมไฟล์หรือรุ่นที่ตรวจ
การทดสอบ คำสั่ง ผลจริง และขอบเขต
ผู้ตรวจและผล หากเกี่ยวข้อง
อุปสรรคหรือสิ่งที่ยังไม่ยืนยัน
เจ้าของและงานถัดไป
```
