# ส่งต่องาน Sentinel

อ่าน [ROADMAP.md](ROADMAP.md) ก่อนเพื่อดูสถานะ เจ้าของงาน และลำดับถัดไป แล้วอ่าน [AGENTS.md](AGENTS.md), [README.md](README.md) และ [plan.md](plan.md) เทียบกับโค้ดปัจจุบัน เอกสารนี้เก็บบริบทและขั้นตอนตรวจรับ Phase 1 ที่ยังต้องดำเนินการ

## สิ่งที่มีแล้วและขอบเขต

- Step 1–2 ใช้ Docker Compose และ PostgreSQL สำหรับ Scanner ข้อมูลสาธารณะ (`backend/services/market_scanner.py`, `GET /api/scans`, `/scanner`) เครื่องเดิมมีประวัติที่นำเข้าจาก SQLite แล้ว 3,157 รอบ รักษาสัญญา API และข้อมูลเดิม ใช้ SQLite เพื่อย้อนกลับตาม README เท่านั้น
- Step 3a–3b มีบัญชีจำลอง A–D แยกกัน บัญชีละ $1,000 มีสมุดรายการถาวรใน PostgreSQL และจับคู่ A กับ D ด้วย fixture ออฟไลน์ (`backend/trading/equities.py`, `backend/database/paper.py`) ราคาหุ้นจาก Yahoo ที่ `GET /api/stocks` เป็นราคาอ้างอิงแบบอ่านอย่างเดียว ใช้ดูกราฟและอาจล่าช้า การจับคู่ต้องใช้ bid/ask พร้อมปริมาณและสถานะ halt จากชุดข้อมูลที่เหมาะสม
- Step 4 มีกฎ v2.0 และรอบจำลอง A ผ่าน `record_cycle` ใน trial `step4:<id>` (`backend/trading/risk.py`, `backend/trading/cycles.py`) ต้องป้อนรอบต่อเนื่องด้วย fixture รวมรอบไม่มีสัญญาณและรอบข้อมูลล่ม ปัจจุบันยังไม่มี worker ซื้อขายอัตโนมัติ การทดสอบ D ที่มีเป็นรายการ SPY จาก fixture ยังต้องพิสูจน์ Buy & Hold ตามเกณฑ์ Phase 1
- Step 5 มี Dashboard อ่านอย่างเดียวที่ `/` (`web/app/page.tsx`, `GET /api/portfolio`) ค่าเริ่มต้นเป็น `step3b` ส่วน `GET /api/paper` อ่านรอบ `step3b` โดยตรง พอร์ตมีหน่วยเงิน 10⁻¹⁰ USD และจำนวน 10⁻⁶ หุ้น API พอร์ตคืน 404 เมื่อไม่พบ trial และ 503 เมื่ออ่านหรือกระทบยอดไม่ได้
- ทุกระยะเป็น **Paper Trading เท่านั้น** ห้ามเชื่อมกระเป๋า เก็บ Private Key สร้าง เซ็น ส่งธุรกรรมจริง หรือสลับไปเงินจริง AI ห้ามแก้หรือข้าม Risk Engine และห้ามป้อนฟิลด์ `review` เพื่อปลดล็อก ระบบจำลองหุ้นต้องใช้เฉพาะข้อมูลที่มีอยู่ ณ เวลาตัดสินใจ

## คำสั่งตรวจซ้ำ

รันจากรากโปรเจกต์ ใช้ `.venv` เดิมหรือสร้างตาม README ใช้ HTTP จำลองและฐานชั่วคราวสำหรับชุดทดสอบ

```sh
.venv/bin/python -m pytest -q
.venv/bin/python -m backend.trading.risk_demo
(cd web && npm ci && npm run build)
```

PostgreSQL smoke เขียนฐานข้อมูล รวมถึงจำลองความเสียหายเพื่อทดสอบการกระทบยอด ให้ใช้ PostgreSQL 16 ใหม่แบบชั่วคราวเท่านั้น ตัวอย่างนี้ใช้สอง Terminal และใช้พอร์ต `55432` ที่ว่าง

```sh
docker run --rm --tmpfs /var/lib/postgresql/data \
  -e POSTGRES_DB=sentinel_step3b_test -e POSTGRES_PASSWORD=smoke_local_only \
  -p 127.0.0.1:55432:5432 postgres:16
```

เมื่อ PostgreSQL พร้อมรับคำขอผ่านพอร์ตดังกล่าว ให้รันคำสั่งนี้จากอีก Terminal แล้วหยุด container ทดสอบด้วย Ctrl+C

```sh
DATABASE_URL=postgresql://postgres:smoke_local_only@127.0.0.1:55432/sentinel_step3b_test \
  .venv/bin/python -m backend.tests.pg_smoke
```

ผลที่คาดคือ `PG replay, deduplication, isolation and reconciliation passed` สคริปต์ปัจจุบันตรวจการเปิดการเชื่อมต่อใหม่ การเล่นซ้ำ การป้องกันข้อมูลซ้ำ การตรวจยอดผิด และเส้นทาง A บางส่วน เพิ่มหลักฐานการรีสตาร์ตเต็มระบบแยกจาก smoke นี้ ห้ามรันการทดสอบเขียนข้อมูลกับ PostgreSQL ที่ใช้งานอยู่ ห้ามเขียนทับ `sentinel.db` หรือ `backups/` และห้ามใช้ `docker compose down -v` กับระบบเดิม

## เช็กลิสต์ปิด Phase 1

- [ ] ใช้ข้อมูลจำลองที่ทำซ้ำได้ เดินรอบ A ตั้งแต่สัญญาณ ผ่าน Risk Engine จับคู่หลังหน่วงเวลา ปิดสถานะด้วยราคาที่จับคู่ได้ และกระทบยอดเงินสด สถานะ ค่าธรรมเนียม และผลสุทธิจาก Journal
- [ ] ตรวจขอบเขต v2.0 ตาม `plan.md` ได้แก่ งบขาดทุน 1%, วงเงินต่อสถานะ/รวม 10%/30%, สูงสุด 3 สถานะ, stop −10%, take profit +25%, ถือสูงสุด 4 ชม. หรือปิดตลาดก่อน และกฎพักเมื่อขาดทุนติดกัน ขาดทุนรายวัน หรือ drawdown ตรวจว่าเงินสด ความลึกและต้นทุนลดขนาดได้ และยังติดตามปิดสถานะขณะพัก
- [ ] จำลองราคาไม่มี ล้าสมัย ซ้ำ ย้อนลำดับ แหล่งข้อมูลล่ม ราคา gap ผ่าน stop และขายไม่ได้เพราะ halt/ความลึก ตรวจว่าเปิดเพิ่มไม่ได้เมื่อตีมูลค่าไม่ได้ ระบุเหตุผล และปิดได้เมื่อมีราคาที่ใช้ได้จริง ตรวจวันหยุด วันปิดเร็ว และ DST ปฏิทินปัจจุบันรองรับปี 2025–2027
- [ ] กระทบยอด D แยกจาก A ด้วย SPY ตามกฎ Buy & Hold ลงทุนเต็มเงินสดหลังต้นทุนที่ราคาแรกที่ซื้อได้ ใช้เศษหุ้นและบันทึกเงินปันผล แตกหุ้น และ tracking error ตามแผน ตรวจว่าใช้แต่ข้อมูลที่มีอยู่จริงในช่วงทดลองและไม่คัดเฉพาะผลที่ดี
- [ ] ทดสอบคำขอเดิมซ้ำ ID เดิมแต่ข้อมูลต่าง และการรีสตาร์ตด้วยฐานทดสอบ ยืนยันยอดและสถานะออกค้างกู้คืนได้ ไม่มีรายการเพิ่มซ้ำ และ trial/พอร์ตไม่ปะปน
- [ ] เปิด Dashboard และ Scanner บน stack ทดสอบหรือตรวจแบบอ่านอย่างเดียวที่พอร์ตเว็บ `3011` ของเครื่องเดิม ตรวจ A–D และ trial, ป้าย `PAPER TRADING`, Equity, Positions, History, Rejections & checks และ API health ตรวจ `/api/scans`, `/api/stocks`, `/api/paper`, `/api/portfolio` และการแสดงผลเมื่อ API ขาดข้อมูลหรือใช้งานไม่ได้

บันทึกผลและหลักฐานใน `ROADMAP.md` และอัปเดตช่องตรวจรับใน `plan.md` เมื่อผ่านเกณฑ์ครบ เก็บหลักฐานเคสที่ยังไม่ผ่านและติดตามงานวิจัยแยกจากเกณฑ์ตรวจรับเดิม

## ลำดับงานตรวจรับและวิจัย

- [ ] ตรวจหลักฐาน Phase 1 ด้วย `docs/phase1-audit.md` และสคริปต์ที่ยังไม่ติดตาม `scripts/phase1_audit.py` โดยรัน `.venv/bin/python scripts/phase1_audit.py` ควบคู่เช็กลิสต์ข้างต้น ผลออฟไลน์ไม่รับรอง live feed หรือ forward test
- [ ] อ่าน `docs/crypto-spot.md` และ `docs/crypto-market-data.md` โดยไฟล์ที่ยังไม่ติดตาม `backend/trading/spot.py` และ `backend/providers/kraken.py` มี replay ในหน่วยความจำและ Kraken preflight อ่านอย่างเดียวบางส่วนแล้ว ยังต้องเชื่อมและตรวจตามเกณฑ์ระยะ 2 โดยไม่ถือว่า preflight อนุมัติการเทรด
- Step 9C เสร็จในเครื่องแล้ว ดู [รายละเอียด](docs/crypto-journal.md) และ [Journal](backend/database/spot.py) สถานะและข้อจำกัดอยู่ใน `ROADMAP.md`
- [ ] ทำ 9D เชื่อม Kraken แบบอ่านอย่างเดียวผ่าน Risk v2.0 ไปยังการจับคู่ spot จำลอง Journal และ Dashboard หน่วย USD โดยข้อมูล stale ต้องหยุดเปิดสถานะใหม่
- [ ] ทำ 9E ตรวจรีสตาร์ต รายการซ้ำ แหล่งข้อมูลล่ม และกระทบยอด USD ก่อนฐาน C และงานวิจัย ตรวจเกณฑ์ Phase 1 ที่เหลือแยกกัน สมมติฐาน A1–A4 และ Nightweave v2.1 แยกจาก v2.0 รวมทั้ง B1–B3, C1–C4 และการเทียบ AI ยังไม่ผ่าน ส่วน B4 อยู่ระยะ 4 ไม่เริ่ม forward โดยอัตโนมัติ
- [ ] Main อ่าน `docs/sentinel-skills.md` เลือกสกิลตามงานและรันเฉพาะข้อมูลสังเคราะห์ออฟไลน์ จากนั้นประสาน Codex Developer, AGY reviewer อ่านอย่างเดียว และ Codex Risk & QA ตาม `AGENTS.md` แยกผลสกิลจากคำตัดสินผู้ตรวจทั้งสอง
