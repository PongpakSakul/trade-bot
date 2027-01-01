# Crypto B journal และการกู้คืน

Journal นี้ใช้กับ replay แบบออฟไลน์ของพอร์ต B เท่านั้น แยกตารางจาก paper journal เดิมและไม่เชื่อมต่อกระเป๋าหรือส่งคำสั่งจริง ผู้เรียกต้องเปิด transaction แล้วเรียก `initialize(db, trial, fee_bps=10, slip_bps=10)` ก่อน จากนั้นใช้ `record(db, trial, event_id, event)` และ commit เอง หรือ rollback ทั้ง transaction เมื่อเกิดข้อผิดพลาดของฐานข้อมูล `restore(db, trial)` ตรวจและเล่นเหตุการณ์ใหม่ทั้งหมดภายใต้ row lock

เหตุการณ์มีรูป `{"kind": "advance", "args": {"now": 1000}}` รองรับ `advance`, `monitor`, `quote`, `submit`, `fill`, `exit` โดย args ตรงกับเมธอด Replay และ quote เป็น object ที่มีทุกฟิลด์ของ Quote ผลคืนเป็น `(state, outcome)` โดย outcome บอก `accepted` และ `reason` การปฏิเสธทางธุรกิจยังบันทึกผลข้างเคียง เช่น การเลื่อนเวลาและล้าง quote ผู้เรียกต้อง commit แม้ outcome ถูกปฏิเสธหากต้องการรักษาผลนั้น

ใช้ event ID เดิมกับเนื้อหาเดิมเมื่อไม่แน่ใจว่า commit สำเร็จหรือไม่ การใช้ ID เดิมกับเนื้อหาต่างกันจะถูกปฏิเสธ ค่า fee และ slippage ผูกกับ trial การตรวจลำดับ snapshot ผลลัพธ์ และ checksum ช่วยตรวจความเสียหายโดยไม่ใช่ลายเซ็นหรือหลักฐานป้องกันผู้แก้ฐานข้อมูลที่คำนวณ checksum ใหม่ได้ การทดสอบ SQLite ไม่จำลองการล็อก PostgreSQL

การ retry เหตุการณ์เก่าคืน outcome เดิมพร้อม **state ล่าสุด** ของ trial ไม่ใช่ snapshot ณ เวลาที่บันทึกเหตุการณ์นั้น ทุกครั้งที่อ่านหรือเขียนจะ replay เหตุการณ์ทั้งหมด จึงใช้เวลาเพิ่มตามจำนวนเหตุการณ์และเก็บ snapshot ทุกเหตุการณ์ ควรจำกัดขนาด trial ตามภาระงาน เวอร์ชัน Risk และ trial ถูกผูกใน config และ checksum; การเปลี่ยนเวอร์ชันต้องมีแนวทาง migration แยกก่อนนำข้อมูลเดิมมาใช้
