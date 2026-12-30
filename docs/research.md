# Step 7B: สมุดบันทึกวิจัยออฟไลน์

โมดูลนี้บันทึกหลักฐานเท่านั้น ไม่รัน backtest ไม่ตัดสินนัยสำคัญ และไม่มีสิทธิ์ส่งคำสั่งซื้อขาย ใช้ไฟล์ SQLite แยกชื่อ `*.research.db` บน local disk ที่เลือกเอง ห้ามใช้ฐานใช้งานจริงหรือโฟลเดอร์ backups ไฟล์ `.db` ถูกละจาก Git อย่าใส่ข้อมูลลับหรือข้อมูลจริงในตัวอย่าง

ตัวอย่างสังเคราะห์จากรากโปรเจกต์ (Python 3.9+):

```sh
demo=$(mktemp -d)
demo=$(cd "$demo" && pwd -P)
export demo
.venv/bin/python - <<'PYDEMO'
import hashlib, json, os
from pathlib import Path
p = Path(os.environ['demo'])
data = (json.dumps({'order_id': 'one', 'now': 1580515200000, 'quotes': {}}) + '\n').encode()
(p / 'cycles.jsonl').write_bytes(data)
events = {
    'revision': {'id':'r1', 'type':'revision', 'family':'demo', 'hypothesis':'สมมติฐาน', 'reason':'เริ่มต้น', 'falsifier':'ผลไม่เป็นบวก'},
    'trial': {'id':'t1', 'type':'trial', 'revision':'r1', 'strategy_version':'cycles-1', 'dataset_version':'fixture-1', 'dataset_sha256':hashlib.sha256(data).hexdigest(), 'risk_version':'v2.0', 'seed':0, 'params':{}, 'train_start':'2020-01-01T00:00:00Z', 'train_end':'2020-02-01T00:00:00Z', 'holdout_start':'2020-02-01T00:00:00Z', 'holdout_end':'2020-03-01T00:00:00Z'},
    'attempt': {'id':'attempt1', 'trial':'t1', 'mode':'cycles', 'exposure':'holdout'},
    'repeat': {'id':'attempt2', 'trial':'t1', 'mode':'cycles', 'exposure':'holdout', 'repeat_of':'attempt1'},
}
for name, value in events.items():
    (p / (name + '.json')).write_text(json.dumps(value), encoding='utf-8')
PYDEMO
.venv/bin/python -m backend.research --db "$demo/demo.research.db" append "$demo/revision.json"
.venv/bin/python -m backend.research --db "$demo/demo.research.db" append "$demo/trial.json"
.venv/bin/python -m backend.research --db "$demo/demo.research.db" replay "$demo/attempt.json" "$demo/cycles.jsonl"
.venv/bin/python -m backend.research --db "$demo/demo.research.db" replay "$demo/repeat.json" "$demo/cycles.jsonl"
.venv/bin/python -m backend.research --db "$demo/demo.research.db" validate
.venv/bin/python -m backend.research --db "$demo/demo.research.db" snapshot
```

รหัส event ต้องคงที่ การส่งซ้ำเนื้อหาเหมือนเดิมเป็น no-op ส่วนเนื้อหาที่ขัดกันถูกปฏิเสธ ลำดับและเวลา UTC ที่บันทึกจริงใช้สร้าง `snapshot --as-of 2020-01-01T00:00:00Z` โดยไม่รวม event ที่บันทึกภายหลัง แม้ข้อมูลภายในกล่าวถึงอดีต กำหนดช่วงเป็น UTC แบบครึ่งเปิด `[start,end)` และวาง trial ก่อน run; การแก้สมมติฐานให้เพิ่ม revision ใหม่พร้อม `previous`, `reason`, `falsifier` และ family เดิม

ชนิด event อื่น: `holdout_view` ต้องมี `trial`, `start`, `end`, `reason` ก่อนดูข้อมูลทุกครั้ง รวมการดูซ้ำ; `run` ต้องมี `trial`, `status` (`completed` หรือ `failed`), `exposure` (`training` หรือ `holdout`), `reason` เมื่อ failed และ `metrics` เป็น object สำหรับผลที่มีคะแนน หากใช้ holdout ต้องระบุ `view` ที่บันทึกไว้แล้ว `selection` ต้องมี `trial`, `reason`; `rejection` เพิ่ม `reopen_criteria` ตัวเลือก `repeat_of` อ้าง run ก่อนหน้าของ trial เดิม เนื้อหาและผลต้องตรงกัน แต่การอ้างเองไม่ถือเป็น replay ที่ตรวจสอบแล้ว

สำหรับ replay ให้สร้าง spec JSON เช่น `{"id":"scan-attempt1","trial":"t1","mode":"scans","exposure":"holdout"}` แล้วรัน `.venv/bin/python -m backend.research --db "$demo/demo.research.db" replay "$demo/spec.json" "$demo/data.jsonl"` โดย trial ต้องประกาศ SHA-256 ของ bytes ในไฟล์จริง ใช้ `strategy_version` เป็น `scanner-1` หรือ `cycles-1` ให้ตรงโหมด seed ของ cycles เป็น 0 และ risk version ต้องตรงผล cycles เวลาแต่ละแถวต้องอยู่ในช่วงที่ประกาศ ระบบบันทึก attempt และการเปิด holdout ก่อนอ่านไฟล์ บันทึกผลล้มเหลวแม้ replay ตรวจไม่ผ่าน และบันทึก hash ของผลเมื่อสำเร็จ ไม่มีคะแนนจาก replay; gap หรือ partial ถือว่าล้มเหลว `repeat_of` จะนับว่าตรวจซ้ำแล้วเฉพาะ replay ที่ hash ผลตรงกับ run ก่อนหน้า

รายงานแสดงการเปิด holdout ซ้อนช่วงทั้งข้าม revision และชื่อ trial รวมถึงประวัติที่มีอยู่ก่อนประกาศ trial การไม่มีรายการซ้อนไม่ยืนยันว่าช่วงสะอาด เพราะไม่มีทางรู้กิจกรรมที่ไม่ได้บันทึก ตัวเลขเป็นขั้นต่ำที่สังเกตได้ ไม่ใช่จำนวนการทดลองอิสระ สถานะความครบถ้วนจึงเป็น unknown เสมอ hash chain ตรวจการแก้ไขภายในลำดับที่ยังมีอยู่ แต่ไม่ป้องกันการลบหางหรือแทนที่ทั้งไฟล์โดยผู้มีสิทธิ์เขียน เก็บสำเนาและ hash ภายนอกเพื่อเทียบเอง SQLite lock ใช้บน local disk ไม่รับประกัน network filesystem

การนำช่วงฝึกของ run ก่อนหน้ามาประกาศเป็น holdout ใหม่จะแสดงใน `prior_training_runs_at_trial` และ holdout view แต่ละรายการใช้กับ run หรือ replay attempt ได้เพียงครั้งเดียว ต้องบันทึก view ใหม่สำหรับการเข้าถึงครั้งถัดไป

`prior_training_runs_at_view` แสดง run ฝึกก่อนเวลาที่ดู holdout แต่ละครั้ง รวม run ที่เกิดหลังประกาศ trial แล้ว
