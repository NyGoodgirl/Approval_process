# Test Ladder — ลำดับทดสอบระบบ approval (ฉบับปัจจุบัน)

เอกสารนี้ใช้เขียน test case: ระบุว่าแต่ละสคริปต์พิสูจน์อะไร ใช้/สร้างข้อมูลอะไร cleanup หรือไม่ เขียน Azure SQL จริงหรือไม่ และส่งการ์ดจริงหรือไม่
อธิบาย flow ของระบบเอง ดู `docs/flow_reference.md` · โครงสร้างตาราง ดู `docs/wide_layout.md` · ผลทดสอบ end-to-end ในอดีต ดู `docs/test_results_events.md`

ตรวจเมื่อ 2026-11-19: ผลของ `tests/` ในตารางชั้น 3 มาจาก log ของ `scripts/_run_old_tests.py` (รัน 2026-11-19 10:54, ทุกชุดผ่าน; **ไม่ได้รันซ้ำตอนเขียนเอกสาร**).
ที่รันซ้ำและยืนยันแล้ว: `sandbox/_verify_wide_flow.py` ทั้ง 2 shape (29/29), `_verify_excel_export.py` (19/19), `_verify_resend_guard.py` (3/3), `_verify_escalate_race.py` (3/3; escalate เป็น legacy แล้ว), `_verify_unique_index.py` (PASS),
`run/_demo_merge.py`, `sandbox/_seed_and_preview.py` + `_seed_cleanup.py`, stack mock (`mock_callback_server.py` + `simulate_scg_approve.py` + `probe_callback.py`) และ `GET /health` ของ `callback_app` บน uvicorn

---

## 0. อ่านก่อนรัน

| เรื่อง | รายละเอียด |
|---|---|
| Python | `.venv/bin/python` (Windows: `py`). macOS ต้อง `export DYLD_LIBRARY_PATH=/opt/homebrew/opt/openssl@3/lib` ไม่งั้น ODBC Driver 18 โหลด OpenSSL ไม่ได้ |
| DB | ทุกอย่างในชั้น 2-7 (ยกเว้นชั้น 1 และ 6b) ต่อ **Azure SQL จริง** ตาม `.env` (`AZURE_SQL_*`) ต้องเข้าถึง server ได้ (VPN/วง network องค์กร) ตรวจด้วย `scripts/_ping_db.py` (บอกแค่ yes/no) |
| ไม่มี DB แยกสำหรับเทสต์ | เทสต์ใช้ key เฉพาะของตัวเอง (prefix `zz`, `__test`, `__smoke`, `cbtest`, `__WIDE_TEST_*` ฯลฯ) และลบตอนจบ (รวมกรณีล้ม) แต่ยังเป็นตารางเดียวกับของจริง |
| อย่ารันพร้อมกัน | (1) เทสต์ CANONICAL ปิด `routing_rule.active` ของ source อื่นชั่วคราวแล้วเปิดคืนตอนจบ จึงห้ามรันพร้อม scheduler/คนอื่น (2) ใช้ cycle และตาราง snapshot รายเดือนชนกัน: `test_sap_split` 2095, `test_scan_unified` และ `_verify_wide_flow` 2096 (`NON_SAP_2096MM`; ใช้ชื่อ `NON_SAP_209602` ร่วมกัน), `test_expire_and_resend`/`test_approval_snapshot` 2097, `test_unified` 2098-2099, `test_snapshot` 2099 แต่ละชุด DROP ตาราง `NON_SAP_<cycle ของตัวเอง>` ตอนเริ่มและจบ |
| กู้ rule ที่ค้าง | ถ้าเทสต์ค้างกลางทาง: `scripts/_rule_state.py save` ก่อนรัน, `diff` หลังรัน, `restore` เพื่อคืน `active`/`closed_from_cycle` (บันทึกเฉพาะ key กับสถานะ ไม่เก็บอีเมล) |
| ไฟล์ผลที่เขียนลง repo root | `_runall_result.txt` (`_run_all.py`), `_snapresult.txt` (`test_snapshot`), `_snapshot_result.txt` (`test_approval_snapshot`), `_unifiedresult.txt` (`test_unified`), `_scanunified_result.txt` (`test_scan_unified`). ไฟล์ที่ไม่ได้รันล่าสุดเป็นของเก่า (เช่น `_runall_result.txt` ปัจจุบันเป็นผลของ 10 ชุด ก่อนเพิ่ม `test_source_discovery`) |
| ส่งการ์ดจริง | มีเฉพาะชั้น 7 (ถ้าไม่ใช้โหมดไม่ส่งเมล), `run/_test_send_scg.py` และ `run/demo.ps1` ต้องมี `POWER_AUTOMATE_FLOW_URL` ใน `.env` และการ์ดไปถึงกล่องจดหมายของ owner/admin ใน `routing_rule` จริง ที่เหลือไม่ยิง Power Automate (เทสต์ที่เรียก `send_card` ใช้ `dry_run=True` = เทียบเท่า CLI `--no-send` ซึ่งยัง clone snapshot และบันทึก PENDING จริงแต่ไม่ยิง PA) |
| ข้อมูลทดสอบจริงที่ห้ามลบ | การ์ด `NON_SAP_UPPC:6590` รอบ `2026-11` (APPROVED, snapshot 3 เวอร์ชัน x 111 แถว) ที่ `_verify_excel_export.py` อ่าน การ์ด `NON_SAP_UPPC:6590` รอบ `2026-12` และ `SAP_0250:0250` รอบ `2026-11`..`2027-02` ที่เหลือจากการทดสอบ end-to-end และตาราง `dbo.NON_SAP_202611`, `dbo.SAP_202611`, `dbo.NON_SAP_202612`, `dbo.SAP_202612` |

---

## 1. ภาพรวมลำดับ (รันจากบนลงล่าง)

| ชั้น | ชุด | ต้องมี DB | ส่งการ์ดจริง | ใช้เมื่อ |
|---|---|---|---|---|
| 1 | unit ไม่แตะ DB: `tests/test_expire_cutoff_unit.py` | ไม่ | ไม่ | ทุกครั้งก่อนเริ่ม |
| 2 | schema guard: `tests/smoke_schema.py` | ใช่ | ไม่ | หลังแก้ `sql/schema.sql` |
| 3 | regression ชุดหลัก: `tests/_run_all.py` (11 ชุด) | ใช่ | ไม่ | ทุกครั้งที่แก้โค้ด `src/` |
| 4 | WIDE (ระบบจริง): `sandbox/_verify_wide_flow.py` x2, `_verify_excel_export.py` | ใช่ | ไม่ | หลังแก้ clone/merge/snapshot/export/closure/retention |
| 5 | guard เฉพาะจุด: `_verify_resend_guard.py`, `_verify_escalate_race.py`, `_verify_unique_index.py` | ใช่ | ไม่ | หลังแก้ `approval_store.py` / unique index |
| 6 | callback: in-process, mock, uvicorn จริง, tunnel | ตามขั้น | ไม่ | หลังแก้ `callback_app.py` / ย้าย host |
| 7 | end-to-end ตามปฏิทินของ 1 cycle | ใช่ | **ใช่** (หรือโหมดไม่ส่งเมล) | ก่อนขึ้น prod / ตรวจหลัง deploy |

---

## 2. ชั้น 1-2 — unit และ schema

| สคริปต์ | checks | พิสูจน์อะไร | ข้อมูล / cleanup / ผลกระทบ |
|---|---|---|---|
| `tests/test_expire_cutoff_unit.py` | 20 (รวม grace 60 นาที, clamp `expires_at` ตามเส้นตัด, `mark_decision` หลังเส้นตัดได้ EXPIRED, คำเตือนอายุสั้น) | `_cycle_cutoff` (cycle `YYYY-MM` -> 00:00 ICT วันที่ 1 เดือนถัดไป, ธ.ค. ข้ามปี, cycle ผิดรูปแบบคืน `None`); ก่อนเส้นตัด EXPIRED แล้ว resend; ตั้งแต่เส้นตัด EXPIRED ค้างไม่ resend; ตรงเส้นตัดพอดีนับเป็น lapse; ยังไม่หมดอายุไม่แตะ | ใช้ connection/store ปลอม + `send_card` ปลอม **ไม่แตะ DB ไม่ใช้ network** ไม่มีอะไรต้อง cleanup. อยู่นอก `_run_all.py` |
| `tests/smoke_schema.py` | 4 | constraint ของ `source_registry`: `source_key` ที่มี space ท้ายถูกปฏิเสธ, `AB01` กับ `ab01` เป็นคนละ key (collation CS), `status` นอก CHECK ถูกปฏิเสธ, `source_system` นอก `NON_SAP`/`SAP` ถูกปฏิเสธ | เขียน/ลบแถว `source_registry` ที่ key ขึ้นต้น `__smoke` ลบท้ายสุด. อยู่นอก `_run_all.py` |

---

## 3. ชั้น 3 — `tests/_run_all.py` (regression, ต่อ Azure SQL จริง)

รัน: `.venv/bin/python tests/_run_all.py` (exit 0 = ผ่านทุกชุด, 1 = มีชุด fail; เขียนสรุปลง `_runall_result.txt`). รันทีละชุดได้ `.venv/bin/python tests/<ไฟล์>.py` (exit 1 ถ้ามี FAIL)
`scripts/_run_old_tests.py [outdir]` (untracked, ไม่บังคับ) รันครบ **13 ชุด** (ชุดใน `_run_all.py` + `smoke_schema` + `test_expire_cutoff_unit`) ทีละชุด เก็บ output เต็มใน `/tmp/approval_tests/<ชื่อ>.log` (timeout 900 วินาที/ชุด) ไม่แตะ `_runall_result.txt`
`scripts/_test_prereqs.py` ตรวจแบบอ่านอย่างเดียวว่าตาราง/object ที่เทสต์เดิมต้องใช้ยังอยู่ครบ

ชุดที่ 1-10 ใช้เส้นทางเดิมแบบ CANONICAL (7 คอลัมน์ + `attributes_json`, ตาราง `*_old7`, ODS `dbo.hr_position` / `dbo.ods_source_b` / `dbo.ods_source_c` / `dbo.zz_ods_expire`)
ซึ่งยังอยู่ใน DB และโค้ดเพื่อ regression ไม่ใช่เส้นทางที่ source จริงใช้ (source จริงเป็น WIDE; ดูชั้น 4). (ข้อความใน docstring ของบางชุดที่เขียนว่า "merge เข้า `non_sap_target`" เป็นของเดิม ตอนนี้เทสต์ชี้ไปตาราง `*_old7`)
**ไม่มีชุดไหนใน `tests/` ทดสอบ clone/merge/snapshot แบบ WIDE** (`test_source_discovery` ทดสอบเฉพาะการหา/ตรวจ/วางแผนลงทะเบียน source ของ WIDE แบบอ่านอย่างเดียว) ส่วน WIDE ทดสอบด้วย `sandbox/_verify_wide_flow.py` ในชั้น 4

| # | ไฟล์ | checks | พิสูจน์อะไร | ข้อมูลทดสอบ | cleanup |
|---|---|---|---|---|---|
| 1 | `test_store_azuresql.py` | 7 | state machine ของ `ApprovalStatusStore`: การ์ด version เก่า = `STALE_CARD`, กดหลังหมดอายุ = `EXPIRED`, `list_loadable` ใช้ `<` กับ cutoff, `responded_at == cutoff` ไม่ถูกโหลด, resubmit REJECTED -> PENDING v+1, `mark_decision` ซ้ำครั้งที่สอง = `NOT_PENDING` (atomic), key มี space ท้ายถูก TRIM | แถว `approval_status` ที่ `cycle_id` ขึ้นต้น `__test` | ลบท้ายสุด |
| 2 | `test_scan_load.py` | 12 | `scan_load.py` (legacy, อ่าน source สด): insert/update/delete(track DELETED)/nochange, guard (source ว่าง, key ซ้ำ, ลบเกินเกณฑ์), idempotent, ไม่ข้ามบริษัท | บริษัท `ZZT1`/`ZZT2`, source `ZZT_SRC`, ตาราง legacy `dbo.hr_position` + `dbo.hr_position_target`, request/cycle ขึ้นต้น `zz` | ลบท้ายสุด |
| 3 | `test_scan_load_log.py` | 4 | `scan_load_log` ถูกเขียนทุกรอบ: `LOADED` + จำนวน insert, update/delete/nochange, `SKIPPED_EMPTY_SOURCE`, ทุกบริษัทในรอบเดียวใช้ `run_id` เดียวกัน | `ZZL1`/`ZZL2`, `ZZL_SRC` (ตาราง legacy เหมือนข้อ 2) | ลบท้ายสุด |
| 4 | `test_expire_and_resend.py` | 6 | `expire_and_resend()` (เรียกเป็นฟังก์ชันด้วย `dry_run=True` = เทียบเท่า CLI `--no-send`: เขียน DB จริงแต่ไม่ยิง PA): หมดอายุ -> EXPIRED + resend PENDING v+1, ยังไม่หมดอายุไม่แตะ, APPROVED ไม่ถูกแตะ, resend ซ้ำ version เดินต่อ, summary นับถูก, cycle ข้ามเดือน = lapse ไม่ resend | source `ZZT_SRC`/บริษัท `1000`, cycle `2097-01`/`2097-02`, ODS ชั่วคราว `dbo.zz_ods_expire`, target `dbo.non_sap_target_old7` | ลบ status + config (`cycle_id`/`source_key` ขึ้นต้น `zz`) |
| 5 | `test_callback_endpoint.py` | 7 | `callback_app` ผ่าน FastAPI `TestClient` (in-process ไม่เปิดพอร์ต) ต่อ DB จริง: `approve_happy`, `reject_happy`, `stale_card` (`REJECTED_STAMP`/`STALE_CARD`), `ignored_click_logged_as_IGNORED` (`approval_log.processing_status=IGNORED`), `duplicate` (`DUPLICATE_IGNORED`), `unauthorized` (`UNAUTHORIZED_RESPONDER`), `auth_token` (401) | cycle ขึ้นต้น `cbtest`, source `__CBTEST_SRC`; ตั้ง `CALLBACK_TOKEN=test-token` (ถ้าไม่มีใน env) และ `CALLBACK_ALLOW_UPN_FALLBACK=1` ก่อน import app | ลบท้ายสุด |
| 6 | `test_snapshot.py` | 8 | `snapshot.py` (legacy) สร้าง `NON_SAP_<yyyyMM>`: เก็บเฉพาะ `is_active=1`, รันซ้ำ = `SNAPSHOT_SKIPPED`, `--overwrite` สลับแบบ atomic, guard `SNAPSHOT_BLOCKED` (exit 2), `--force` ข้าม guard, `__tmp` ค้างไม่ทำให้ล้ม, log `scan_load_log`, `source_system='NON_SAP'` | `SNAP1`/`SNAP2`, `SNAP_SRC`, cycle `2099-01..12`; **ปิด `routing_rule` active ของ source อื่นชั่วคราว** | ลบข้อมูล, DROP `dbo.NON_SAP_2099MM`(+`__tmp`), เปิด rule คืน |
| 7 | `test_unified.py` | 23 | `unified_load.merge_one`/`run_closures` แบบ CANONICAL ตาม `docs/design_unified_target.md`: ไม่ปนข้าม source (insert/update/delete), merge ซ้ำไม่เปลี่ยน, hash คงที่, collation, `REJECTED_OLDER_CYCLE`, view ผิดสัญญาถูกจับตั้งแต่ clone (clone ล้ม + merge ได้ `FAILED_NO_SNAPSHOT` และ freshness เป็น `FAILING`), closure (scope, ข้าม threshold, บริษัทที่ไม่เคยโหลด, ตามเก็บรอบที่พลาด), `post_snapshot`, freshness flag | `SOURCE_B`/`SOURCE_C` (`dbo.ods_source_b`/`_c`), บริษัท `BTEST`/`CTEST`, cycle `2098-NN`/`2099-NN`; ปิด rule NON_SAP อื่นชั่วคราว | ลบข้อมูล, DROP `dbo.NON_SAP_2098MM`/`2099MM`, เปิด rule คืน |
| 8 | `test_scan_unified.py` | 8 | `scan_unified.py`: merge APPROVED หลาย source, `load_status=LOADED` + `load_batch_key=cycle:source:company`, ไม่ปน source, การ์ดซ้ำถูก unique index ปฏิเสธ, รันซ้ำไม่ merge ซ้ำ, source ที่ view ไม่มี -> `FAILED` ไม่ crash, สร้าง snapshot, มี fail -> `SNAPSHOT_SKIPPED_DUE_TO_FAILURE` | `DEMO_B`/`DEMO_C`/`NOVIEW_X`, บริษัท `ZB`/`ZC`/`ZX`, cycle `2096-NN`; ปิด rule อื่นชั่วคราว | ลบข้อมูล (รวมแถวที่ `cycle_id LIKE '2096-%'`), DROP `dbo.NON_SAP_2096MM`, เปิด rule คืน |
| 9 | `test_approval_snapshot.py` | 15 | snapshot ตอนส่งการ์ด (`snapshot_source.clone_on_send`): ภาพครบทุกแถว, **ODS แก้หลังส่ง merge ยังได้ชุดที่ส่ง** (หัวใจ), ODS เพิ่ม/ลบหลังส่งไม่กระทบ, แถวที่ไม่อยู่ใน snapshot = DELETED, key กลับมา = ACTIVE, resend v2 merge หยิบ v2, snapshot ว่าง = `SKIPPED_EMPTY_SOURCE`, ไม่มี header = `FAILED_NO_SNAPSHOT`, จำนวนแถวไม่ตรง header = `FAILED_SNAPSHOT_INCOMPLETE`, clone ซ้ำ = `ALREADY_EXISTS`, trim ค่า, cv ไม่ตรง = `FAILED_NO_SNAPSHOT` | `SOURCE_B`/บริษัท `BSNAP`, cycle `2097-NN`; ปิด rule NON_SAP อื่นชั่วคราว | ลบท้ายสุด + เปิด rule คืน |
| 10 | `test_sap_split.py` | 10 | แยกปลายทางตามระบบ: registry NON_SAP -> `non_sap_target_old7`, rule `source_system=SAP` ทับ registry -> `sap_target_old7`, registry SAP -> `sap_target_old7`; ไม่ปนข้ามตาราง, snapshot `NON_SAP_<yyyyMM>` กับ `SAP_<yyyyMM>` แยกกัน, รันซ้ำไม่เพิ่มแถว, DELETED อยู่เฉพาะ `sap_target`, ค่าระบบที่ไม่รองรับถูกปฏิเสธ, CHECK ของ `sap_target` | source `ZZSPLIT_N`/`_S`/`_R`, บริษัท `ZZSPN`/`ZZSPS`/`ZZSPR`, cycle `2095-01`/`2095-02` | ลบท้ายสุด, DROP snapshot `2095MM`, เปิด rule คืน |
| 11 | `test_source_discovery.py` | 30 | **อ่านอย่างเดียว ไม่เขียน DB**: จัดประเภทชื่อ view (`hr.v_sap_<บริษัท>` / `hr.v_non_sap_<ชื่อ>`; demo/`sap_no_company`/test view ถูกเมิน), `resolve` (หนึ่ง/ไม่มี/หลาย source), หา source จริงจาก `hr` (`6590` -> `NON_SAP_UPPC`, `0740` -> `SAP_0740`), ตรวจ view ผิดรูปก่อนลงทะเบียน, แถว List ที่เว้น source: หาจาก Company+System, ปฏิเสธพร้อมเหตุผล (ไม่พบ/System ผิด/System ว่าง), แผนลงทะเบียน (ไม่เขียนจริง) | ต้องมี view ใน `hr` และ source ที่ลงทะเบียนแล้ว `NON_SAP_UPPC` (บริษัท 6590), `SAP_0740` (บริษัท 0740) | ไม่มีอะไรต้อง cleanup |

ผลล่าสุดที่ตรวจ: ชุด 1-11 ผ่านทั้งหมดรวม 130 checks (7+12+4+6+7+8+23+8+15+10+30) บวก `smoke_schema` 4 และ `test_expire_cutoff_unit` 9 = 143
ตัวเลขเก่า 99 passed / 10 ชุด ใน `_runall_result.txt` เป็นของก่อนเพิ่ม `test_source_discovery` และไม่ตรงกับ `test_callback_endpoint` ปัจจุบัน (เดิม 6 checks ตอนนี้ 7)

---

## 4. ชั้น 4 — เส้นทาง WIDE ที่ source จริงใช้

### 4.1 `sandbox/_verify_wide_flow.py --shape non_sap|sap` (29 checks ต่อ shape)

| | non_sap | sap |
|---|---|---|
| source ทดสอบ | `__WIDE_TEST_UPPC` ครอบ `hr.v_non_sap_uppc` (key `scg_employee_id`) | `__WIDE_TEST_SAP0740` ครอบ `hr.v_sap_0740` (key `personnel_number`) |
| บริษัท | บริษัทที่มีแถวมากสุดใน view (ตอนตรวจ `6590` 111 แถว) | เช่นเดียวกัน (ตอนตรวจ `0740` 17 แถว) |
| ตารางที่เขียน | `approval.approval_snapshot_non_sap`, `dbo.non_sap_target` | `approval.approval_snapshot_sap`, `dbo.sap_target` |

ลำดับที่พิสูจน์ (cycle `2096-01` = A, `2096-02` = B, `2096-03` = ปิดบริษัท):

| ขั้น | checks |
|---|---|
| ลงทะเบียน source `layout=WIDE` + rule | view มี >= 3 แถว |
| clone ตอนส่งการ์ด (A) | จำนวนแถว snapshot = จำนวนแถว `hr`; `count_rows` = header; `summary_by_status` ของ WIDE ได้ Active/New Joiner/Resigned (ไม่ว่างแล้ว); clone ซ้ำ = `ALREADY_EXISTS` |
| merge A | `LOADED` insert ทุกแถว; target มี ACTIVE 1 แถวต่อพนักงาน; คอลัมน์ข้อมูลถูกคัดลอก (ไม่ใช่แค่ key); merge ซ้ำไม่เปลี่ยน (0/0/0) |
| clone B แล้วแก้ **ที่สำเนา snapshot** (ไม่แตะ `hr`): แก้ 1, ลบ 1, เพิ่ม 1 | merge B: `LOADED`, inserted 2 (เวอร์ชันใหม่ + พนักงานใหม่), updated 1 (ปิดเวอร์ชันเก่า), deleted 1; แถว DELETED เก็บข้อมูลพนักงาน; ประวัติ `is_active=0` = 2; ไม่มี active ซ้ำ |
| export | `sharepoint_export._read_snapshot_rows` อ่านจาก snapshot ได้ครบแถว และจำนวนคอลัมน์ = `company_code` + คอลัมน์ข้อมูลที่ไม่ถูกซ่อน |
| monthly snapshot `dbo.<ระบบ>_209602` | mixed WIDE + CANONICAL active -> `SNAPSHOT_BLOCKED reason=mixed_layouts`; snapshot สำเร็จ; จำนวนแถว = ทุก `is_active=1` ของ target ทั้งตาราง (รวม source จริงอื่นและแถว DELETED) = `hr_rows + 1 + others`; คอลัมน์ = target - `row_sk` + `snapshot_cycle` + `snapshot_taken_at`; มี PK |
| retention | ตั้ง `captured_at` ย้อน 400 วัน แล้ว `_purge_snapshot(days=365)` ลบ header 2 แถวกับแถว WIDE ของ source ทดสอบเท่านั้น (เปลี่ยนเงื่อนไข lifecycle ให้จำกัดที่ source ทดสอบ) |
| closure (`closed_from_cycle='2096-03'`) | `run_closures` ได้ `CLOSED` 1 รายการของ source ทดสอบ; ไม่เหลือ ACTIVE; ทุกพนักงานมีแถว DELETED (`hr_rows + 1`); ปิดซ้ำไม่ทำอะไร; `send_monthly.plan_sends` ข้ามบริษัทนี้ |

ผลกระทบ: เขียนลงตาราง WIDE จริงด้วย `source_key` ทดสอบ, สร้างและลบ `dbo.NON_SAP_209602` / `dbo.SAP_209602`, ลบทุกอย่างของ source ทดสอบตอนเริ่ม (ที่ค้างจากรอบก่อน) และตอนจบ (`finally`), ไม่ยิง PA, ไม่แตะ rule/การ์ดของ source จริง ใช้เวลา ~7 วินาที
ข้อควรระวัง: (1) `run_closures("2096-03", system=...)` หยิบ **ทุก** rule ที่ active และ `closed_from_cycle <= 2096-03` ยังไม่ `CLOSED` ไม่ใช่เฉพาะ source ทดสอบ จึงไม่รันขณะมี rule จริงตั้ง `closed_from_cycle` ค้าง (2) monthly snapshot ใช้ `force=True` (ข้าม guard ความครบ) (3) ถ้ามีตาราง `dbo.NON_SAP_209602` ที่ไม่ใช่ของสคริปต์ จะ `SystemExit` ไม่แตะ

### 4.2 `sandbox/_verify_excel_export.py` (19 checks, อ่านอย่างเดียว)

ไม่เขียน DB ไม่อัปโหลด ไม่เขียนไฟล์ลงดิสก์ (สร้าง Excel ในหน่วยความจำ). ต้องมีการ์ด/snapshot ของ **`NON_SAP_UPPC` / บริษัท `6590` / รอบ `2026-11` อยู่แล้วจริง 111 แถว** (hard-code `len(rows) == 111`) ดังนั้นการ์ดนี้ต้องถูกส่งไว้ก่อน
พิสูจน์: คอลัมน์ซ่อนเป็นค่าเริ่มต้น (`_DEFAULT_HIDDEN` 17 ชื่อ) ไม่อยู่ในไฟล์ทั้ง 2 ระบบ, ลำดับคอลัมน์คงเดิม, `EXPORT_HIDE_COLUMNS` แทนที่รายการเริ่มต้น (`-` = ไม่ซ่อน, ไม่สนตัวพิมพ์), sheet `records` หัวตารางตัวหนา + freeze `A2`, ค่าขึ้นต้น `=` เป็นข้อความไม่ใช่สูตร, layout CANONICAL เดิม (6 คอลัมน์) ยังสร้างได้
ไม่ทดสอบการอัปโหลดขึ้น SharePoint: ทดสอบด้วย `src/sharepoint_export.py --source-key K --routing-value C --cycle YYYY-MM` (ต้องมี snapshot ของ cycle นั้น; อัปไฟล์จริงตามชื่อ `{source_key}_{company}_{cycle}.xlsx` ใต้ `{SP_ROOT_FOLDER}/{cycle}/`)

---

## 5. ชั้น 5 — guard เฉพาะจุดใน `approval_store`

| สคริปต์ | checks | พิสูจน์อะไร | ข้อมูล / cleanup |
|---|---|---|---|
| `sandbox/_verify_resend_guard.py` | 3 | `register_send(expected_card_version=...)` ที่ version ไม่ตรงโยน `RaceLostError` และไม่เขียนทับแถว APPROVED; ตรงแล้วเขียนได้ (resend ปกติ) | cycle `zzguardtest`, request `GUARD:1` ลบก่อนและหลัง |
| `sandbox/_verify_escalate_race.py` | 3 | owner approve ที่ cv=1 ระหว่าง escalate (`mark_escalated` -> `register_send(expected PENDING, cv=1)`) ทำให้ escalate แพ้ (`RaceLostError`) และ APPROVED ไม่หาย; แถว PENDING จริง escalate ได้ | cycle `zzescrace`, request `ESC:1` ลบก่อนและหลัง |
| `sandbox/_verify_unique_index.py` | PASS/FAIL (ไม่นับ) | มี unique index `UX_status_one_card_per_company` (`is_unique`, filtered) และ insert แถวที่ 2 ของ (cycle, source, company) เดียวกันถูกปฏิเสธ (`IntegrityError`) | insert ใน transaction แล้ว **ROLLBACK เสมอ** (cycle `2099-01`, source `VERIFY_SRC`, บริษัท `9999`) ไม่ทิ้งแถว |

ทั้งสามเขียน `approval.approval_status` จริงชั่วคราว ไม่ยิง PA exit 0 เมื่อผ่าน (`_verify_unique_index.py` พิมพ์ผลแต่ exit 0 เสมอ ต้องอ่านบรรทัด `ผล:`)

---

## 6. ชั้น 6 — callback

| ขั้น | วิธี | ใช้ DB | พิสูจน์ |
|---|---|---|---|
| 6a in-process | `tests/test_callback_endpoint.py` (ชั้น 3 ข้อ 5) | ใช่ | logic ทั้งหมดของ endpoint ยกเว้น network |
| 6b mock ในเครื่อง | terminal 1: `.venv/bin/python sandbox/mock_callback_server.py --port <พอร์ตว่าง>` · terminal 2: `.venv/bin/python sandbox/simulate_scg_approve.py --callback-url http://localhost:<พอร์ต>/approval/callback --decision APPROVE|REJECT [--duplicate] [--comment ...]` และ `.venv/bin/python sandbox/probe_callback.py --url ... [--no-token] [--print-curl]` | ไม่ | รูปแบบ payload + Bearer + validate (`ApprovalDecision.validate`) + idempotency/latest-card ใน memory เท่านั้น |
| 6c callback จริงในเครื่อง | `CALLBACK_ALLOW_UPN_FALLBACK=1 .venv/bin/python -m uvicorn callback_app:app --app-dir src --host 127.0.0.1 --port <พอร์ตว่าง>` แล้ว `curl http://127.0.0.1:<พอร์ต>/health` (ควรได้ `{"status":"ok"}`) และยิงผลด้วย `scripts/_post_decision.py` หรือ `_post_callback.py` | ใช่ | authz owner/admin, claim, stamp, `approval_log` กับการ์ดที่มีอยู่จริง |
| 6d ผ่าน tunnel | เปิด ngrok static domain ชี้พอร์ตเดียวกัน (`docs/callback_tunnel_setup.md`) แล้ว `curl https://<domain>/health` และ `probe_callback.py --url https://<domain>/approval/callback [--no-token]` | ใช่ | เข้าถึงจากอินเทอร์เน็ต + Bearer (401 เมื่อไม่มี token) |

รายละเอียดที่ต้องรู้ของแต่ละเครื่องมือ

| เครื่องมือ | พฤติกรรมจริง |
|---|---|
| `mock_callback_server.py` | ใช้ `http.server` ของ stdlib ไม่ต่อ DB เขียน log ลง `sandbox/callback_received.log.jsonl` (gitignore) อ่าน `CALLBACK_TOKEN` จาก `.env` (`--no-auth` ข้ามการตรวจ; **ข้ามเองเมื่อ token ว่าง** ต่างจากของจริงที่ตอบ 503) endpoint `GET /health`, `POST /approval/callback`, `GET /log`. **ไม่ตรวจว่าผู้กดเป็น owner/admin และไม่รู้จักการ์ดใน DB** ตอบ `COMPLETED` กับ request_id ใดก็ได้; token ผิดตอบ 401 `{"status":"UNAUTHORIZED","detail":"bad bearer token"}` (ของจริง `{"detail":"unauthorized"}`) |
| `simulate_scg_approve.py` | สร้างการ์ดด้วย `card_builder.build_payload` จริงด้วยค่าปลอม (request_id `SANDBOX-SCG`, cycle `2026-11`, ป้ายบริษัท `1000`; ไม่มีแถวใน DB และไม่เรียก DB) แล้วยิงผลตาม `data` ของปุ่มไปที่ `--callback-url` (default `http://localhost:8080/approval/callback`). ค่า `HR_POSITION` ที่ปรากฏเป็นแค่ป้ายใน payload ไม่เกี่ยวกับ source ที่เลิกใช้. **ใช้กับ callback จริงไม่ได้ผล** (ได้ `UNAUTHORIZED_RESPONDER` / `UNKNOWN_REQUEST`) |
| `probe_callback.py` | ยิง 1 ครั้งด้วย request_id `PROBE-SCG` (ตอบ `COMPLETED` จาก mock; **จาก callback จริงได้ HTTP 200 `UNAUTHORIZED_RESPONDER` `UNKNOWN_REQUEST` ซึ่งหมายถึง "เข้าถึงได้ + auth ผ่าน" ไม่ใช่ COMPLETED** แม้สคริปต์จะพิมพ์ ✅) ไม่เขียน DB (ปฏิเสธก่อน claim). `--no-token` ควรได้ 401. `--print-curl` พิมพ์ curl ให้วางใน flow โดยไม่ยิง |
| `scripts/_post_decision.py REQUEST_ID CYCLE APPROVE\|REJECT [--responder UPN] [--no-token] [--bad-token] [--event-id ID] [--card-version N] [--url ...]` | อ่าน `event_id`/`card_version`/`waiting` ของการ์ดจาก `approval_status` เอง; default `--responder` = `waiting` (UPN owner), default URL `http://127.0.0.1:18765/approval/callback`; ใช้ token จาก `.env` พิมพ์ HTTP status + JSON |
| `scripts/_post_callback.py --source-key K --company C --cycle YYYY-MM --responder UPN [--decision] [--url]` | เหมือนกัน แต่ระบุด้วย source/company; default URL `http://127.0.0.1:8099/approval/callback`; ส่ง `responder_object_id` ว่าง จึงต้องเปิด `CALLBACK_ALLOW_UPN_FALLBACK=1` และ rule ต้องไม่มี object id |

ผลที่คาดของ callback จริง (ยืนยันด้วย `tests/test_callback_endpoint.py`; ตารางเต็มใน `docs/callback_tunnel_setup.md`):
กดใบล่าสุดที่ PENDING = `COMPLETED`; `event_id` ซ้ำ = `DUPLICATE_IGNORED`; อีกคนกดหลังตัดสินแล้ว = `REJECTED_STAMP`/`NOT_PENDING`; ใบเก่า = `STALE_CARD`; เลย `expires_at` = `EXPIRED` (สามกรณีหลังบันทึก `approval_log` เป็น `IGNORED`); ผู้กดไม่ใช่ owner/admin = `UNAUTHORIZED_RESPONDER`/`NOT_OWNER_OR_ADMIN`; Bearer ผิด 401; token ฝั่ง server ว่าง 503
ส่วน network ของการ์ดข้าม tenant (Teams ข้าม tenant) ไม่ได้ใช้: การทดสอบจริงใช้ flow เดียวใน tenant MSC ส่งอีเมล Outlook ถึง owner และ admin แล้วยิงผลกลับ callback (ดู `docs/test_results_events.md`)

---

## 7. ชั้น 7 — end-to-end ตามปฏิทินของ 1 cycle (`YYYY-MM`)

ตัวอย่างใช้ cycle `2026-11`, source `NON_SAP_UPPC`, บริษัท `6590` (ใช้ SAP: `SAP_0740` / `0740` ได้เหมือนกัน). cycle ของการ์ดคือ **เดือนที่ส่ง** (วันที่ 25) และ merge ทำวันที่ 1 ของเดือนถัดไปด้วย `--cycle` เดิม

### 7.0 เตรียมก่อนวันที่ 25

| รายการ | วิธี / ผลที่ต้องเห็น |
|---|---|
| รอบนี้ยังไม่มีการ์ดของบริษัท | `send_monthly` ข้ามบริษัทที่มีแถว `approval_status` ของ cycle นั้นแล้ว (ทุกสถานะ). ตรวจ `.venv/bin/python scripts/_preflight_full_flow.py 2026-11` |
| rule และ source active | `.venv/bin/python scripts/_show_company_state.py NON_SAP_UPPC 6590` ต้องเห็น `routing_rule.active=1` และ `source_registry.active=1`. ตั้ง `Active=Yes` ใน SharePoint List แล้ว sync: `.venv/bin/python scripts/sp_set_active.py --company 6590 --yes` -> `.venv/bin/python src/sync_routing_from_sharepoint.py` (sync เขียนค่า `Active` จาก List ทับ DB ทุกวัน) |
| ทุก rule อื่นที่ active จะถูกส่งด้วย | `send_monthly` ส่งให้ **ทุกบริษัทที่ active** ถ้าไม่ต้องการ ให้ใช้ `--source-key` หรือเปิดเฉพาะบริษัททดสอบ (ตอนตรวจ 2026-11-19 ทุก rule ใน DB เป็น `active=0`) และ monthly snapshot วันที่ 1 จะ `BLOCKED` ถ้ามีบริษัท active อื่นที่ไม่ได้ merge (ข้อ 7.5) |
| ผู้รับการ์ดเป็นของจริง | owner/admin ใน `routing_rule` ได้รับอีเมลจริง. ถ้าไม่ต้องการส่งเมล ใช้โหมดไม่ส่งเมลด้านล่าง |
| callback พร้อมรับการกด | ชั้น 6c/6d เปิดอยู่ (ถ้าจะให้คนกดจริง ต้องมี tunnel + flow ชี้ URL ถูก); ตั้ง `CALLBACK_ALLOW_UPN_FALLBACK=1` เฉพาะ dev เมื่อ rule ไม่มี object id |
| ค่าอ้างอิงจำนวนแถว | `SELECT COUNT(*) FROM hr.v_non_sap_uppc WHERE company_code = '6590'` (SAP: `hr.v_sap_0740`). จดไว้เปรียบเทียบ |

**โหมดไม่ส่งเมล** (ทดสอบ DB/สถานะล้วน ไม่มีการ์ดถึงใคร): ขั้นวันที่ 25 ใช้ `send_card.py --no-send` (ข้อ 7.1; `--dry-run` เป็นแผนล้วนไม่สร้างการ์ด), วันที่ 26 ใช้ `expire_and_resend.py --no-send`, การกดใช้ `scripts/_post_decision.py` ยิง uvicorn ในเครื่อง; ข้ามวันที่ 25/26 ได้ด้วย `--now` ในวันเดียว (escalate เลิกใช้แล้ว ไม่มีขั้นวันที่ 30)
`--no-send` เรียก `send_card(dry_run=True)` จึง clone snapshot ใหม่และบันทึกการ์ดใหม่ในฐานข้อมูลจริง แต่ไม่ยิง Power Automate และไม่ export Excel (ไฟล์เดิมใน SharePoint ไม่ถูกเขียนทับ)

### 7.1 ตารางสรุป

| วัน | คำสั่ง | สถานะการ์ดที่คาดหลังรัน |
|---|---|---|
| 25 | `.venv/bin/python src/send_monthly.py --cycle 2026-11 [--source-key NON_SAP_UPPC]` (ดูแผนก่อน: เติม `--dry-run`) | `PENDING`, `card_version=1` |
| 26 | `.venv/bin/python src/expire_and_resend.py --now 2026-11-26T12:00:00+07:00 --source-key NON_SAP_UPPC` (แผนก่อน: `--dry-run`; ไม่ส่ง: `--no-send`) | v1 `EXPIRED` -> `PENDING` `card_version=2`, `resend_count=1`, `action=RESEND` |
| 26-31 | ผู้อนุมัติกดการ์ด หรือ `scripts/_post_decision.py NON_SAP_UPPC:6590 2026-11 APPROVE --responder <UPN owner>` | `APPROVED` (ถ้ากด) |
| 1 (ธ.ค.) | `.venv/bin/python src/scan_unified.py --cycle 2026-11 --cutoff 2026-12-01T00:00:00+07:00 [--dry-run] [--no-snapshot]` | `APPROVED` -> `load_status=LOADED` |

### 7.2 วันที่ 25: `send_monthly` (Flow 1)

คำสั่งเลือก `routing_rule.active=1` ที่ `source_registry.active=1` ข้ามบริษัทที่ `closed_from_cycle <= cycle` หรือที่มีการ์ดของ cycle นี้แล้ว แล้วเรียก `send_card` ทีละบริษัท (ล้มบริษัทเดียวไม่หยุดตัวอื่น)

| ผลที่คาด | รายละเอียด |
|---|---|
| stdout | `รอบ 2026-11: บริษัท active N, จะส่ง n, ข้าม m`; ต่อบริษัท `[SENT] <source>/<company> -> <owner>, <admin> (R แถว)`; จบด้วย `สรุป: ส่ง x, ล้มเหลว y, ข้าม z`. `--dry-run` พิมพ์ `[DRY-RUN] จะส่ง ...` และ **ไม่เขียนอะไร** |
| exit code | 0 ส่ง/ข้ามหมด, 1 มีบริษัทล้ม (`[FAIL]` ที่ stderr), 2 fatal หรือ `--cycle` ไม่ใช่ `YYYY-MM` |
| `approval_status` | 1 แถว `request_id=<source>:<company>`: `PENDING`, `card_version=1`, `record_count = จำนวนแถว snapshot`, `expires_at = notified_at + 24 ชม.`, `action=SENT`, `waiting = owner` |
| snapshot | `approval_snapshot_header` 1 แถว (cycle, source, company, `card_version=1`, `row_count`) และแถวใน `approval_snapshot_non_sap` (SAP: `_sap`) เท่ากับ `row_count` |
| ผู้รับ | owner เสมอ + admin ถ้ามี คนละ `event_id`; PA ตอบ 202 ต่อคน. ไฟล์ Excel `{source_key}_{company}_{cycle}.xlsx` ใต้ `{SP_ROOT_FOLDER}/{cycle}/` (ล้มได้: การ์ดไปโดยไม่มีปุ่ม View) |
| รันซ้ำ | ข้ามบริษัทนั้นด้วย `ส่งการ์ดรอบนี้ไปแล้ว` ไม่ส่งซ้ำ ไม่เปลี่ยนแถว |

ทางเลือกไม่ส่งเมล: `send_card.py --source-key NON_SAP_UPPC --routing-value 6590 --cycle 2026-11 --no-send` **ยัง clone snapshot และบันทึก PENDING จริง** (ข้ามเฉพาะการยิง PA และการ export) ทำให้ `send_monthly` ข้ามบริษัทนี้ของ cycle ต่อไป ล้างได้ด้วย `.venv/bin/python scripts/_undo_dry_run_card.py NON_SAP_UPPC 6590 2026-11 --yes` (ไม่มี `--yes` = ดูอย่างเดียว; ปฏิเสธถ้าไม่ใช่ PENDING แถวเดียว) ถ้าแค่ต้องการดูแผน (ไม่เขียนอะไร; เห็นผู้รับ, `rows_in_hr_now`, `columns_match`, `existing_card`) ใช้ `--dry-run`: exit 0 = `PLANNED`, 1 = `WOULD_FAIL`

**ตรวจ (1): จำนวน snapshot = `hr`**

```
.venv/bin/python scripts/_e2e_verify.py snapshot 2026-11
```
สำหรับทุกการ์ดของ cycle นั้น (ยกเว้น source `HR_POSITION`) ต้อง `PASS`: `snapshot rows == view rows == header.row_count` และข้อมูลทุกคอลัมน์ของ snapshot เท่ากับ view `hr` (เทียบสองทางด้วย `EXCEPT`) ต้องรันก่อนที่ `hr` เปลี่ยน เพราะเทียบกับ view ปัจจุบัน
ตรวจมือ: `SELECT row_count FROM approval.approval_snapshot_header WHERE cycle_id='2026-11' AND source_key='NON_SAP_UPPC' AND company_code='6590'` เท่ากับ `COUNT(*)` ของ `hr` ข้างต้น และ `approval_status.record_count`

### 7.3 วันที่ 26: `expire_and_resend` (Flow 3)

ข้อควรรู้ก่อนทดสอบ
- ตามตาราง scheduler (06:00 ทุกวัน) การ์ดที่ส่ง 06:30 วันที่ 25 มี `expires_at` 06:30 วันที่ 26 งาน 06:00 วันที่ 26 จึงข้าม (`skipped_not_due`) และ resend ครั้งแรกเกิดวันที่ 27. การทดสอบด้วย `--now` ให้ใช้เวลาหลัง `expires_at` (เช่น `2026-11-26T12:00:00+07:00`)
- `--now` มีผลเฉพาะการเทียบ `expires_at` และเส้นตัดรายเดือน; `notified_at`/`expires_at` ของใบใหม่ใช้นาฬิกาเครื่องจริง ค่าที่ไม่มี offset ใน `--now` ตีความเป็น ICT
- `--dry-run` = **แผนล้วน** ไม่เขียน DB ไม่ส่งอะไร. `--no-send` = ทำกับ DB จริง (EXPIRED + clone snapshot ใหม่ + บันทึกการ์ดใหม่) แต่ไม่ยิง PA ไม่ export. ไม่ใส่ทั้งสอง = ทำจริงและยิง PA จริง

| คำสั่ง | ผลที่คาด |
|---|---|
| `... --dry-run --now 2026-11-26T12:00:00+07:00 --source-key NON_SAP_UPPC` | `[PLAN] 2026-11/NON_SAP_UPPC:6590 v1: EXPIRE แล้ว resend เป็น v2`; JSON `plan_only=true`, `planned=1`; ตรวจว่า DB ไม่เปลี่ยน (ยัง PENDING v1) |
| รันจริงหรือ `--no-send` | พิมพ์ `EXPIRED: ...` แล้ว `RESENT : ... v2`; JSON `checked=1, expired=1, resent=1, lapsed=0, errors=0` |
| DB หลังรัน | `status=PENDING`, `card_version=2`, `resend_count=1`, `action=RESEND`, `waiting=owner`; header ใหม่ `card_version=2` (clone ใหม่ ณ ตอนนั้น); ใบ v1 ใช้ไม่ได้ (callback ตอบ `STALE_CARD`) |
| การ์ดที่ APPROVED/REJECTED แล้ว | ไม่ถูกหยิบ (หยิบเฉพาะ PENDING) |
| ใบที่ยังไม่ถึง `expires_at` | `skipped_not_due` ไม่แตะ |
| `--now` ตั้งแต่ `2026-12-01T00:00:00+07:00` | EXPIRED แล้ว **ไม่ resend** (`lapsed`, LAPSED) แถวค้าง `EXPIRED` |

ตรวจ (1) ซ้ำได้: `scripts/_e2e_verify.py snapshot 2026-11` เทียบ header ของ `card_version` ปัจจุบัน (v2) กับ view `hr` ณ ตอนนี้

### 7.4 (เลิกใช้) escalate_to_admin (Flow 4)
**เลิกใช้ (legacy) ไม่อยู่ในปฏิทินจริงแล้ว:** การ์ดทุกใบ (ใบแรกวันที่ 25 และทุกใบที่ resend รายวัน) ส่งถึง owner และ admin พร้อมกันอยู่แล้ว ส่วน escalate ส่ง `card_version`+1 ให้ admin คนเดียวทำให้การ์ด owner เป็น `STALE_CARD`; `register_tasks.ps1` ถอน task `ApprovalEscalateAdminDaily`. ใช้มือเท่านั้น และรันจริงต้องใส่ `--i-know-this-is-legacy` (ไม่งั้นพิมพ์ `REFUSED` exit 2; `--dry-run` ใช้ได้ไม่ต้องใส่; `run_daily_escalate.ps1` ต้องใช้ `-DryRun`) ข้างล่างเป็นพฤติกรรมเดิมไว้อ้างอิง (ข้ามขั้นนี้ในการทดสอบ end-to-end):

- ทำเฉพาะเมื่อ `now >= (วันที่ 1 ของเดือนถัดไป 00:00 ICT) - lead_days` (default `ESCALATE_LEAD_DAYS=1`) = ตั้งแต่ 00:00 ของวันสุดท้ายของเดือน (พ.ย.: วันที่ 30, ธ.ค.: วันที่ 31). ก่อนหน้านั้นพิมพ์ `ยังไม่ถึงหน้าต่าง escalate ...` และ JSON `in_window=false` (ไม่แตะอะไร). `--force` ข้ามการเช็ก; `--lead-days N` เปลี่ยนหน้าต่าง
- หยิบ `PENDING` ที่ `escalated_at IS NULL` เท่านั้น และต้องมี `admin_upn` ใน rule ไม่งั้น `SKIP (no admin)` (`skipped_no_admin`)
- `--dry-run` = แผนล้วน (`[PLAN] ... จะส่งต่อให้ admin ...`, ไม่แก้ DB); `--no-send` = ทำกับ DB จริงแต่ไม่ยิง PA ไม่ export

| ผลหลังรันจริง/`--no-send` | รายละเอียด |
|---|---|
| stdout | `ESCALATED: 2026-11/NON_SAP_UPPC:6590 v2 -> admin <UPN>` แล้ว `SENT   : ... v3 -> <admin>`; JSON `in_window=true, escalated=1, errors=0` |
| DB | `status` ยัง `PENDING`, `card_version=3`, `escalated_at` มีค่า, `waiting=owner`, header ใหม่ `card_version=3` |
| ผู้รับ | **admin คนเดียว** (ป้าย Escalated); การ์ด v2 ของ owner กลายเป็นใบเก่า -> callback ตอบ `STALE_CARD` |
| รันซ้ำ | `พบ PENDING ที่ยังไม่ escalate 0 ใบ` ไม่ส่งซ้ำ |
| ถ้า owner approve แทรกก่อน | `SKIP (owner decided)` (`skipped_race`) APPROVED ไม่หาย |
| การกด | admin กด v3 -> `APPROVED`, `responder_role=ADMIN`, `acted_on_behalf_of=<UPN owner>` |

### 7.5 วันที่ 1: `scan_unified` (Flow 5)

`--cycle` ต้องเป็นรอบของการ์ด (`2026-11`) ไม่ใช่เดือนปัจจุบัน; wrapper `scheduler/run_monthly_unified.ps1` ใช้เดือนก่อนหน้าให้เองเมื่อไม่ใส่ `-Cycle`. `--cutoff` เทียบกับ `responded_at` แบบ `<` (การกดหลัง cutoff ไม่ถูกโหลดรอบนี้)

ลำดับ: เลือก APPROVED ที่ `responded_at < cutoff` และไม่ `LOADED`/`SUPERSEDED`/`SKIPPED_OLDER_CYCLE` -> `merge_one` ต่อใบจาก snapshot ของ `card_version` ที่ถูก APPROVE (ไม่อ่าน `hr` สด) -> ตั้ง `load_status` -> `run_closures` -> snapshot รายเดือน (เมื่อไม่มี fail)

| คำสั่ง | ผลที่คาด |
|---|---|
| `--dry-run` | ไม่เขียน target/status/snapshot และไม่รัน closure; JSON `dry_run=true`, ผล `merged[].result` เป็น `DRY_RUN` เมื่อผ่านทุก guard; exit 0 เสมอ (guard ที่ล้มอาจเขียนแถว `FAILED_*`/`NO_CONFIG` ลง `scan_load_log`) |
| รันจริง | JSON `status=DONE`, `scanned=<จำนวนการ์ดที่โหลดได้>`, `merged[]` `result=LOADED`, `closures=[]` (ถ้าไม่มีบริษัทปิด), `snapshots.NON_SAP.result=SNAPSHOT` (SAP: `SNAPSHOT` หรือ `SNAPSHOT_NOT_APPLICABLE` ถ้าไม่มีทั้ง rule SAP active และแถว active ใน `dbo.sap_target`), `any_fail=false` |
| `approval_status` | `load_status=LOADED`, `loaded_at` มีค่า |
| `scan_load_log` | 1 แถวต่อบริษัท `result=LOADED`, `source_count = จำนวนแถว snapshot`; โหลดครั้งแรก `inserted = source_count`; รอบถัดไป `inserted`/`updated`/`deleted` ตามการเปลี่ยน (เวอร์ชันที่เปลี่ยนนับ `updated` 1 (ปิดเก่า) + `inserted` 1 (ใหม่)); มีแถว `SNAPSHOT` ต่อระบบ |
| `ops.source_load_status` | `last_cycle_id=2026-11`, `last_result=LOADED`, `active_rows` |
| การ์ดที่ไม่ APPROVED (PENDING / REJECTED / EXPIRED-LAPSED) | ไม่ถูกโหลด -> snapshot รายเดือนของระบบนั้น `SNAPSHOT_BLOCKED` (บริษัทที่ active แต่ไม่มีผล scan = กลุ่ม A; ข้อความแสดงสถานะการ์ดของแต่ละคู่ เช่น `SAP_0250/0250(REJECTED)`) exit 2 |
| exit code | 0 ปกติ (รวม `--dry-run`, `--no-snapshot`), 1 มี merge/closure/snapshot ล้ม (มี fail -> ข้าม snapshot ทั้งหมด `SNAPSHOT_SKIPPED_DUE_TO_FAILURE`), 2 merge ผ่านแต่ snapshot `BLOCKED` |
| รันซ้ำ | `scanned=0` (การ์ด LOADED ไม่ถูกหยิบ), snapshot ที่มีแล้ว = `SNAPSHOT_SKIPPED` exit 0 |

คำสั่งแยกส่วน (ใช้ตอน BLOCKED หรือแก้ย้อนหลัง)
```
.venv/bin/python src/snapshot_unified.py --cycle 2026-11 [--system SAP|NON_SAP] [--overwrite] [--force]   # exit 0 สำเร็จ/ข้าม, 2 BLOCKED, 1 FAILED
.venv/bin/python src/unified_load.py --cycle 2026-11 --closures [--system SAP|NON_SAP]                     # ปิดบริษัทที่ถึง closed_from_cycle เท่านั้น
```
`--force` ข้าม guard ความครบ (ใช้เมื่อคนยืนยันแล้วว่าบริษัทที่ขาดไม่ต้องรอ) และ **ไม่ช่วยเมื่อระบบมีทั้ง source WIDE กับ CANONICAL active** (`reason=mixed_layouts`); `--overwrite` ทับตารางที่มีอยู่ (default `SNAPSHOT_SKIPPED`)

**ตรวจ (2): target = snapshot ที่ถูก APPROVE**
```
.venv/bin/python scripts/_e2e_verify.py target 2026-11
```
สำหรับทุกการ์ด `APPROVED` ต้อง `PASS`: จำนวนแถว `is_active=1 AND row_state='ACTIVE'` ของ (source, company) ใน `dbo.non_sap_target` (SAP: `dbo.sap_target`) = จำนวนแถว snapshot ของ `card_version` ที่ถูก APPROVE, ข้อมูลทุกคอลัมน์เท่ากันสองทาง, ไม่มี `business_key` ซ้ำที่ active.
(การเทียบนี้เหมาะกับการโหลดครั้งแรกของบริษัท หรือรอบที่ไม่มีแถว DELETED ค้าง เพราะนับเฉพาะ ACTIVE และเทียบกับแถว `is_active=1` ทั้งหมด; ถ้าบริษัทเคยมีแถว DELETED ที่ยัง active ให้ตรวจแถว DELETED ด้วย `scripts/_show_flow_state.py NON_SAP_UPPC 2026-11`)
ดูสถานะรวม: `.venv/bin/python scripts/_show_flow_state.py NON_SAP_UPPC 2026-11` (registry, rule, status, header, จำนวนแถวตาม state, `scan_load_log`, `source_load_status`); ทุกตารางที่ flow แตะ: `.venv/bin/python scripts/_e2e_state.py 2026-11`

**ตรวจ (3): ตารางรายเดือน = target**
```
.venv/bin/python scripts/_e2e_verify.py monthly 2026-11
```
ต้อง `PASS` ทั้งระบบ NON_SAP และ SAP ที่มีตาราง: ตาราง `dbo.NON_SAP_202611` / `dbo.SAP_202611` มีอยู่ (ชื่อตาม cycle ไม่ใช่วันที่รัน), จำนวนแถว = จำนวนแถว `is_active=1` ของ target **ทั้งตาราง** (ทุก source/บริษัท รวมแถว DELETED ที่ยัง active), ข้อมูลทุกคอลัมน์เท่ากัน. พิมพ์ `per company` ให้ดู
ถ้า SAP ไม่มีทั้ง rule active และแถว `is_active=1` ใน `dbo.sap_target` จะไม่มีตาราง `SAP_<yyyyMM>` และบรรทัด `... exists` จะ `FAIL` สำหรับ SAP ซึ่งไม่ใช่ข้อผิดพลาดของระบบ (ผล `SNAPSHOT_NOT_APPLICABLE`); ตัดสินจากผลของ `scan_unified`

### 7.6 กรณีที่ควรทดสอบเพิ่มในปฏิทินเดียวกัน

| กรณี | วิธี | ผลที่คาด |
|---|---|---|
| ไม่มีใครกดเลยทั้งเดือน | ข้ามขั้นกด; รัน `expire_and_resend --now 2026-12-01T00:05:00+07:00` | การ์ดที่หมดอายุ -> `EXPIRED` ค้าง ไม่ resend (`lapsed`); `scan_unified` ไม่โหลด -> snapshot `BLOCKED` exit 2 |
| owner กดก่อน admin | กดด้วย `--responder <UPN owner>` แล้วกดอีกคน | คนแรก `COMPLETED`, `responder_role=OWNER`; คนที่สอง `REJECTED_STAMP`/`NOT_PENDING`, `approval_log` `IGNORED` |
| REJECT | `... REJECT` | `status=REJECTED` ไม่ถูกโหลด snapshot `BLOCKED` (ข้อความกลุ่ม A แสดง `<source>/<company>(REJECTED)` พร้อมแนะนำ `resubmit_card.py`) จนกว่า resubmit + approve + `scan_unified` ซ้ำ, `--force` หรือปิด rule |
| resubmit หลัง REJECT/EXPIRED | `.venv/bin/python src/resubmit_card.py --source-key NON_SAP_UPPC --routing-value 6590 --cycle 2026-11 --dry-run` แล้วไม่ใส่ `--dry-run` (ทดสอบ DB ล้วน: `--no-send`) | `--dry-run` = `PLANNED` ไม่แก้ DB; จริง = `RESUBMITTED` `status=PENDING` `card_version`+1 `resend_count`+1 `action=RESEND` `responder_role` ว่าง ส่งถึง owner และ admin; PENDING/APPROVED = `NOT_RESUBMITTABLE`; ไม่มีการ์ด = `NOT_FOUND`. หลังกดใหม่แล้ว approve รัน `scan_unified --cycle 2026-11` ซ้ำ (และ `snapshot_unified.py --overwrite` ถ้ามีตารางของเดือนนั้นแล้ว) |
| ปิดบริษัท | ตั้ง `routing_rule.closed_from_cycle='2026-11'` ขณะ rule ยัง active (SQL เอง) แล้ว `scan_unified` หรือ `unified_load --closures` | ผล `CLOSED` ทุกแถว ACTIVE กลายเป็น DELETED (ข้าม delete threshold); `send_monthly` ข้ามบริษัทตั้งแต่รอบนั้น |
| ลบเกินเกณฑ์ | snapshot ที่แถวหายมากกว่า `SCAN_DELETE_MIN` (10) และเกิน 20% (หรือ `delete_threshold_pct`) ของ active | `FAILED_DELETE_THRESHOLD` ไม่แตะ target exit 1 ข้าม snapshot |

ล้างข้อมูลของ source ทดสอบเพื่อรัน cycle ซ้ำ: `.venv/bin/python scripts/_reset_source_test_data.py NON_SAP_UPPC --system NON_SAP [--drop-table NON_SAP_202612] [--yes]` (ไม่มี `--yes` = นับอย่างเดียว) ลบ `approval_status`, `approval_log`, snapshot, แถวใน target ของ source นั้น และ `ops.source_load_status` (เก็บ `scan_load_log`) **อย่าใช้กับ source/cycle จริงที่ต้องเก็บ เช่น `NON_SAP_UPPC` รอบ `2026-11`**

---

## 8. สคริปต์ที่ใช้ไม่ได้แล้ว หรือไม่ควรรันกับระบบปัจจุบัน

ตรวจแต่ละไฟล์เมื่อ 2026-11-19 (ระบุวิธีตรวจ). สาเหตุร่วม: source ทดสอบ `HR_POSITION` ถูกเลิกใช้ (`source_registry.active=0`, `layout=CANONICAL`, rule ทั้ง 45 ปิดหมด) และ `ConfigStore.get_source`/`resolve_routing` กรอง `active = 1`

| ไฟล์ | สถานะ | เหตุผล / วิธีตรวจ |
|---|---|---|
| `run/demo.ps1` (default `-SourceKey HR_POSITION`) | **ใช้ไม่ได้** | `send_card` หยุดด้วย `ไม่พบ config สำหรับ source_key=HR_POSITION, routing_value=1000 (seed source_registry + routing_rule ก่อน)` (รันแล้ว). ถ้าใส่ `-SourceKey` ของ source ที่ active จะส่งการ์ดจริง (`--expiry-hours 0`) แล้ว expire+resend; `-DryRun` ใช้ `--no-send` ให้ขั้นส่ง (ต้องมีการ์ดจริงเพื่อให้ขั้น expire ทำงาน; บันทึก PENDING จริง) ส่วนขั้น expire ใช้ `--dry-run` เป็นแผนล้วน (ไม่เกิด v2) |
| `sandbox/demo_snapshot_keep.py` (source `HR_POSITION`, บริษัท `DEMO9`, cycle `2099-12`) | **ใช้ไม่ได้** | `merge_one` คืน `NO_CONFIG` (source ไม่ active) และ query ผลลัพธ์ท้ายสคริปต์เลือกคอลัมน์ `record_status`/`attributes_json` จาก `dbo.non_sap_target` ซึ่งปัจจุบันเป็นตาราง WIDE ไม่มีคอลัมน์เหล่านั้น (ตรวจจากโค้ด; ไม่ได้รัน เพราะทิ้งข้อมูลค้างโดยตั้งใจ: `ods_hr_position`, `routing_rule`, snapshot, status ของ `DEMO9`) |
| `sandbox/cleanup_demo9.py` | ใช้ได้ (ล้างของค้าง) | ลบข้อมูล `DEMO9` ที่ `demo_snapshot_keep.py` ทิ้งไว้เท่านั้น ไม่เกี่ยวกับ flow ปัจจุบัน |
| `sandbox/simulate_scg_approve.py`, `probe_callback.py` กับ callback จริง | ใช้ไม่ได้ผลกับ callback จริง | ปั้น `request_id` ปลอม ไม่มีแถวใน DB จึงได้ `UNAUTHORIZED_RESPONDER`/`UNKNOWN_REQUEST`. **ยังใช้กับ `mock_callback_server.py` ได้** (ตรวจแล้วเมื่อ 2026-11-19: `COMPLETED`, และ 401 เมื่อไม่มี token) ใช้ทดสอบ payload/auth/network เท่านั้น |
| `sandbox/mock_callback_server.py` | ใช้ได้ แต่ไม่ใช่ callback จริง | ไม่ต่อ DB ไม่ตรวจสิทธิ์ owner/admin ใช้เป็นตัวแทนเมื่อไม่มี ODBC เท่านั้น |
| `run/_manual_resend.py` | **ใช้ได้กับ source ที่ active** | ตัวอย่างใน docstring (`--request HR_POSITION:1000`) ใช้ไม่ได้ ต้องเป็นการ์ดที่ยัง `PENDING` ของ source ปัจจุบัน เช่น `--cycle 2026-11 --request SAP_0740:0740`. bump `card_version` ก่อนแล้วจึงเรียก `send_card` ถ้า rule ถูกปิดหรือ source ไม่ active `send_card` ล้มหลัง bump แล้ว (version เพิ่มโดยผู้รับไม่ได้ใบใหม่). `--dry-run` = แผนล้วน (พิมพ์ว่าจะ bump เป็น cv+1 ไม่เขียนอะไร); `--no-send` = bump + บันทึกการ์ดจริงแต่ไม่ยิง PA |
| `scripts/seed_config.py` | **อย่ารัน** (ปฏิเสธเอง: exit 2 เว้นแต่ใส่ `--i-know-this-is-legacy`) | MERGE `HR_POSITION` (source_table `dbo.hr_position`) และ rule `HR_POSITION/1000` โดยตั้ง `active = 1` ทั้งคู่ = เปิด source ที่เลิกใช้กลับมา (ไม่ได้รัน; อ่านจากโค้ด). แทนที่ด้วย SharePoint List + `sync_routing_from_sharepoint.py` |
| `scripts/seed_companies.py` (default `--source HR_POSITION`) | เลิกใช้ (ปฏิเสธเอง: exit 2 เว้นแต่ใส่ `--i-know-this-is-legacy`; `--dry-run` ยังพิมพ์ได้; เขียน `routing_rule` ตรง) | seed `routing_rule` ของ `HR_POSITION` จาก `data/Companycode-name.xlsx` (ไม่ได้รัน). ผู้อนุมัติ/ชื่อบริษัทปัจจุบันมาจาก SharePoint List (`scripts/sp_seed_companies.py` ใส่ทุกบริษัทเป็นแถวปิด) |
| `run/demo-unified.ps1` | **ใช้ไม่ได้** | เรียก `run/_demo_unified_seed.py`, `_demo_unified_run.py`, `_demo_unified_show.py` ซึ่งไม่มีอยู่ใน `run/` (ตรวจรายชื่อไฟล์) |
| `run/send.ps1`, `run/show-log.ps1` | ใช้ได้ แต่ตัวอย่างในหัวไฟล์ใช้ `HR_POSITION` | ใส่ source ปัจจุบัน; `send.ps1` ส่งการ์ดจริง (`-DryRun` = แผนล้วน, `-NoSend` = สร้างการ์ดไม่ยิง PA); `show-log.ps1` default filter `DEMO_` และเขียน `_show_log_out.txt` |
| `run/status.ps1` (`_status.py`) | ใช้ได้บางส่วน | ส่วน `approval_status` และ EXPIRED ค้างใช้ได้ (รันแล้ว) แต่ส่วนตารางปลายทางอ่าน `dbo.hr_position_target` (legacy) ไม่ใช่ `non_sap_target`/`sap_target` ใช้ `scripts/_show_flow_state.py` แทน |
| `run/scan.ps1`, `run/snapshot.ps1`, `scheduler/run_monthly_scan.ps1` | legacy | เรียก `scan_load.py` / `snapshot.py` ของเส้นทาง CANONICAL (อ่าน source สด -> `hr_position_target`) ไม่ใช่งานจริงของระบบ ใช้ `scan_unified.py` / `snapshot_unified.py` แทน. task `ApprovalScanLoadMonthly` ถูกเลิกแล้ว |
| `run/demo-merge.ps1` (`_demo_merge.py`) | ใช้ได้ (legacy) | สาธิต `scan_load` แบบ CANONICAL ด้วยบริษัท `DEMO1`/source `DEMO_SRC` cycle `2099-01`/`2099-02` ล้างข้อมูลเองตอนจบ (รันแล้ว; INSERT 3 / UPDATE 1 + DELETE 1 + NOCHANGE 1) |
| `run/unified.ps1` (`unified_load.py`) | ใช้ได้ | `-SourceKey -Company` / `-All` / `-Closures`. โหมดคู่เดียวและ `--all` อ่าน snapshot `card_version=1` เสมอ ไม่ดูสถานะการ์ดและไม่ตั้ง `approval_status.load_status` จึงเหมาะกับการแก้มือ ไม่ใช่งานประจำ |
| `run/_test_send_scg.py` | ใช้ได้ แต่ส่งอีเมลจริง | ยิง Power Automate ตรงไปหาผู้รับ (ตั้ง `APPROVER_UPN` ในไฟล์) ไม่ต่อ DB ไม่ลงแถวใดๆ การกดการ์ดนี้จะได้ `UNKNOWN_REQUEST` เพราะไม่มีแถว `approval_status` |
| `sandbox/_seed_and_preview.py` + `_seed_cleanup.py` | ใช้ได้ แต่ไม่ทดสอบโค้ดระบบ | insert ข้อมูลปลอมของ `SEED_SRC_A` (registry active, 2 rule active, 2 การ์ด, 1 log) แล้ว query ตัวอย่าง **ต้องรัน `_seed_cleanup.py` ทุกครั้ง** มิฉะนั้น `send_monthly` จะหยิบ `SEED_SRC_A` (rule และ source active) ไปลองส่ง |
| `sandbox/test_write.py` | ใช้ได้ แต่เขียน SharePoint จริง | ตรวจสิทธิ์เขียนของ Service Principal (สร้าง/ลบโฟลเดอร์ ไฟล์ และ list ชั่วคราว; `--keep` เก็บไว้). ต้องมี `SP_*` ใน `.env`. รันเมื่อไม่มีใครใช้ library นั้น |
| `scripts/cutover_wide_tables.py`, `rename_v2_constraints.py` | ทำไปแล้ว | สลับตาราง WIDE เป็นชื่อสุดท้ายแล้ว ไม่ต้องรัน |

---

## 9. ประวัติ: ladder ของ network (เดิม 4 ชั้น)

| ชั้น | เป้าหมาย | สถานะ |
|---|---|---|
| 0 | mock callback + simulator ในเครื่อง | ผ่าน (ยังรันซ้ำได้ ดูชั้น 6b) |
| 1 | เปิด callback ออก public URL | ผ่านด้วย ngrok static domain (ดู `docs/callback_tunnel_setup.md`) |
| 2 | Flow ฝั่ง tenant SCG ยิง callback กลับ | ไม่ได้ทำตามแผน ไม่มี flow ฝั่ง SCG |
| 3 | การ์ดถึงคนจริงและผลกลับมา | ผ่านในรูปอีเมล Outlook ถึง owner (MSC) และ admin (SCG) จาก flow เดียวใน tenant MSC (ไม่ใช่การ์ด Teams); ผลรายเหตุการณ์ใน `docs/test_results_events.md` |
