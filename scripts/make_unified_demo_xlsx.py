"""
สร้างไฟล์ Excel อธิบายหลักการ Unified Target (รวมหลาย source ลงตารางเดียว)
ครอบ 4 ประเด็น: แยก source, key 3 ส่วน, row_hash ตรวจการเปลี่ยน, delete detection ไม่ข้าม source

รัน: .venv/bin/python scripts/make_unified_demo_xlsx.py
ผลลัพธ์: docs/unified_target_explained.xlsx
"""
from __future__ import annotations

import hashlib
import os

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

# ---------- สไตล์ ----------
TITLE = Font(name="Calibri", size=14, bold=True, color="FFFFFF")
HDR = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
TXT = Font(name="Calibri", size=10)
MONO = Font(name="Consolas", size=9)
BOLD = Font(name="Calibri", size=10, bold=True)

FILL_TITLE = PatternFill("solid", fgColor="2F5496")
FILL_HDR = PatternFill("solid", fgColor="4472C4")
FILL_SRCA = PatternFill("solid", fgColor="FCE4D6")  # ส้มอ่อน
FILL_SRCB = PatternFill("solid", fgColor="DDEBF7")  # ฟ้าอ่อน
FILL_SRCC = PatternFill("solid", fgColor="E2EFDA")  # เขียวอ่อน
FILL_DEL = PatternFill("solid", fgColor="F8CBAD")   # ส้มเข้ม = DELETED
FILL_CHG = PatternFill("solid", fgColor="FFF2CC")   # เหลือง = UPDATE
FILL_KEY = PatternFill("solid", fgColor="D9D9D9")   # เทา = คอลัมน์ key
FILL_NOTE = PatternFill("solid", fgColor="FFF2CC")

THIN = Side(style="thin", color="BFBFBF")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
WRAP = Alignment(wrap_text=True, vertical="top")
CENTER = Alignment(horizontal="center", vertical="center")


def row_hash(record_name, record_status, effective_date) -> str:
    """เลียนแบบสูตร row_hash ฝั่ง SQL (SHA2_256) ตัดด้วย unit separator NCHAR(31)."""
    sep = chr(31)
    parts = [
        (record_name or "<NULL>"),
        (record_status or "<NULL>"),
        (effective_date or "<NULL>"),
    ]
    raw = sep.join(parts).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:12].upper()  # ย่อ 12 ตัวให้พออ่าน


def style_header(ws, row, headers, key_cols=()):
    for ci, h in enumerate(headers, start=1):
        c = ws.cell(row=row, column=ci, value=h)
        c.font = HDR
        c.fill = FILL_HDR if h not in key_cols else FILL_HDR
        c.border = BORDER
        c.alignment = CENTER


def put_title(ws, text, span):
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=span)
    c = ws.cell(row=1, column=1, value=text)
    c.font = TITLE
    c.fill = FILL_TITLE
    c.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 26


def autofit(ws, widths):
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w


# ============================================================
wb = Workbook()

# ---------- Sheet 1: หลักการ ----------
ws = wb.active
ws.title = "หลักการ"
put_title(ws, "Unified Target — รวมหลาย Source ลงตารางเดียวอย่างปลอดภัย", 2)
autofit(ws, [34, 92])

principles = [
    ("ปัญหา", "Source หลายแหล่ง (A, B, C) รวมลง Target เดียว ถ้าเทียบรวมกันโดยไม่แยก source "
              "ระบบอาจตรวจผิดว่า record หาย/เปลี่ยน และ merge ของ source หนึ่งอาจไปลบของ source อื่น"),
    ("1. แยก Source ด้วย source_key",
     "ทุกแถวใน Target มีคอลัมน์ source_key บอกว่ามาจากแหล่งไหน. ตอน merge Source A "
     "ระบบใส่ source_key='A' ใน WHERE ของทุก query (insert / update / delete detection). "
     "ชุดเปรียบเทียบจึงมีแต่แถวของ A เท่านั้น → ไม่มีทางแตะ B หรือ C"),
    ("2. Key จับคู่ record = 3 ส่วน",
     "match record ด้วย (source_key, company_code, business_key) พร้อมกันทั้งสาม. "
     "ต่อให้ A กับ B มี company+business_key ซ้ำกัน ก็เป็นคนละ record เพราะ source_key ต่างกัน"),
    ("3. ตรวจการเปลี่ยนด้วย row_hash",
     "คำนวณ SHA2_256 จากคอลัมน์ข้อมูล (record_name, record_status, effective_date) ที่ฝั่ง SQL ที่เดียว. "
     "hash เท่าเดิม = ไม่เปลี่ยน (ข้าม), hash ต่าง = UPDATE. ไม่ต้องเทียบทีละ cell และไม่ใช้วันที่ update มาตัดสิน"),
    ("4. Delete detection แยก source + มี guard",
     "แถวที่อยู่ใน Target (source=A) แต่หายจาก source รอบนี้ = ถูกมาร์ค DELETED (ไม่ลบจริง เก็บประวัติ). "
     "คิด % การลบจากฐาน active ของ (source A) เท่านั้น. ถ้าลบ > 20% AND > 10 แถว → หยุดเป็น FAILED ให้คนตรวจ. "
     "ถ้า source ดึงมาได้ 0 แถว → SKIPPED ไม่ลบทั้งก้อน (กันข้อมูลมาไม่ครบ)"),
    ("เก็บแบบ versioned (append-only)",
     "ไม่ลบ/ไม่ทับของเก่า. เปลี่ยน = ปิดแถวเก่า (is_active=0, ใส่ valid_to) + เพิ่มแถวใหม่. "
     "ลบ = ปิดแถวเก่า + เพิ่มแถว row_state=DELETED. กลับมา = RE-APPEAR แถว ACTIVE ใหม่"),
    ("ตัวอย่างเคสที่คุณถาม",
     "Source A มี 100 → รอบใหม่เหลือ 98 (หาย 2): หาย 2 ไม่ถึง threshold → มาร์ค 2 แถวนั้นเป็น DELETED, "
     "อีก 98 คงอยู่, Source B และ C ไม่ถูกแตะเลย"),
]
r = 3
for head, body in principles:
    hc = ws.cell(row=r, column=1, value=head)
    hc.font = BOLD
    hc.fill = FILL_KEY
    hc.alignment = WRAP
    hc.border = BORDER
    bc = ws.cell(row=r, column=2, value=body)
    bc.font = TXT
    bc.alignment = WRAP
    bc.border = BORDER
    ws.row_dimensions[r].height = 58
    r += 1

# ---------- Sheet 2: SOURCE (รอบนี้) ----------
ws2 = wb.create_sheet("SOURCE_รอบใหม่")
put_title(ws2, "ข้อมูล SOURCE ที่ดึงมารอบนี้ (cycle 2026-11) — แยก 3 แหล่ง", 6)
autofit(ws2, [12, 14, 16, 16, 16, 40])

src_headers = ["source_key", "company_code", "business_key", "record_name", "record_status", "หมายเหตุ"]
style_header(ws2, 3, src_headers)

# A: เดิม 3 แถว รอบนี้หาย A-003 (จะกลายเป็น DELETED), A-002 เปลี่ยน status
src_rows = [
    ("A", "1000", "A-001", "Alice",   "Active",   "", FILL_SRCA),
    ("A", "1000", "A-002", "Bob",     "Resigned", "สถานะเปลี่ยนจาก Active → Resigned (จะ UPDATE)", FILL_CHG),
    # A-003 หายไปจากรอบนี้ (เดิมมีใน target) → จะถูกมาร์ค DELETED
    ("B", "1000", "B-001", "Carol",   "Active",   "company ซ้ำกับ A แต่คนละ source → คนละ record", FILL_SRCB),
    ("B", "2000", "B-002", "Dan",     "Active",   "", FILL_SRCB),
    ("C", "1000", "A-001", "Eve",     "Active",   "business_key ซ้ำกับ A-001 ของ source A แต่ source=C → คนละ record", FILL_SRCC),
]
r = 4
for sk, comp, bk, name, status, note, fill in src_rows:
    vals = [sk, comp, bk, name, status, note]
    for ci, v in enumerate(vals, start=1):
        c = ws2.cell(row=r, column=ci, value=v)
        c.font = TXT if ci != 6 else Font(name="Calibri", size=9, italic=True)
        c.border = BORDER
        c.alignment = WRAP if ci == 6 else Alignment(vertical="center")
        if ci <= 3:
            c.fill = FILL_KEY
        elif ci <= 5:
            c.fill = fill
    ws2.row_dimensions[r].height = 30
    r += 1

note = ws2.cell(row=r + 1, column=1,
                value="หมายเหตุ: รอบก่อน Source A มี A-001, A-002, A-003. รอบนี้ A-003 ไม่มาแล้ว (หายจริง) "
                      "และ A-002 เปลี่ยนสถานะ. Source B และ C มาครบปกติ.")
ws2.merge_cells(start_row=r + 1, start_column=1, end_row=r + 1, end_column=6)
note.font = Font(name="Calibri", size=9, italic=True)
note.fill = FILL_NOTE
note.alignment = WRAP
ws2.row_dimensions[r + 1].height = 30

# ---------- Sheet 3: TARGET หลัง merge ----------
ws3 = wb.create_sheet("TARGET_หลัง_merge")
put_title(ws3, "DEST TABLE (non_sap_target) หลัง merge รอบ 2026-11 — เก็บทุกเวอร์ชัน", 11)
autofit(ws3, [12, 13, 13, 14, 14, 16, 10, 11, 11, 11, 38])

tgt_headers = [
    "source_key", "company_code", "business_key", "record_name", "record_status",
    "row_hash", "is_active", "row_state", "valid_from", "valid_to", "เหตุการณ์",
]
style_header(ws3, 3, tgt_headers)

# สร้างแถว target: โชว์ประวัติ (เวอร์ชันเก่า is_active=0) + เวอร์ชันปัจจุบัน
def h(name, status, eff="2026-11-01"):
    return row_hash(name, status, eff)

tgt_rows = [
    # A-001 ไม่เปลี่ยน → แถวเดียว active
    ("A", "1000", "A-001", "Alice", "Active",   h("Alice", "Active"),   1, "ACTIVE",  "2026-10-01", "",           "คงเดิม (hash เท่า = NOCHANGE)", None),
    # A-002 เปลี่ยน → เวอร์ชันเก่า (ปิด) + เวอร์ชันใหม่
    ("A", "1000", "A-002", "Bob",   "Active",   h("Bob", "Active"),     0, "ACTIVE",  "2026-10-01", "2026-11-01", "เวอร์ชันเก่า ถูกปิด (valid_to)", FILL_CHG),
    ("A", "1000", "A-002", "Bob",   "Resigned", h("Bob", "Resigned"),   1, "ACTIVE",  "2026-11-01", "",           "UPDATE: hash ต่าง → เวอร์ชันใหม่", FILL_CHG),
    # A-003 หาย → เวอร์ชันเก่า (ปิด) + แถว DELETED
    ("A", "1000", "A-003", "Frank", "Active",   h("Frank", "Active"),   0, "ACTIVE",  "2026-10-01", "2026-11-01", "เวอร์ชันเก่า ถูกปิด", FILL_DEL),
    ("A", "1000", "A-003", "Frank", "Active",   h("Frank", "Active"),   1, "DELETED", "2026-11-01", "",           "DELETE: หายจาก source A รอบนี้ (มาร์ค ไม่ลบจริง)", FILL_DEL),
    # B ไม่ถูกแตะเลย
    ("B", "1000", "B-001", "Carol", "Active",   h("Carol", "Active"),   1, "ACTIVE",  "2026-10-01", "",           "Source B — ไม่ถูกแตะจากการ merge A", FILL_SRCB),
    ("B", "2000", "B-002", "Dan",   "Active",   h("Dan", "Active"),     1, "ACTIVE",  "2026-10-01", "",           "Source B — ไม่ถูกแตะ", FILL_SRCB),
    # C business_key ซ้ำกับ A-001 แต่คนละ record
    ("C", "1000", "A-001", "Eve",   "Active",   h("Eve", "Active"),     1, "ACTIVE",  "2026-10-01", "",           "Source C — business_key ซ้ำ A-001 แต่ source ต่าง = คนละ record", FILL_SRCC),
]
r = 4
for sk, comp, bk, name, status, hv, act, state, vf, vt, ev, fill in tgt_rows:
    vals = [sk, comp, bk, name, status, hv, act, state, vf, vt, ev]
    for ci, v in enumerate(vals, start=1):
        c = ws3.cell(row=r, column=ci, value=v)
        if ci == 6:
            c.font = MONO
        elif ci == 11:
            c.font = Font(name="Calibri", size=9, italic=True)
        else:
            c.font = TXT
        c.border = BORDER
        c.alignment = WRAP if ci == 11 else Alignment(horizontal="center", vertical="center")
        if ci <= 3:
            c.fill = FILL_KEY
        elif state == "DELETED" and ci in (7, 8):
            c.fill = FILL_DEL
        elif fill and ci in (4, 5, 7, 8):
            c.fill = fill
    ws3.row_dimensions[r].height = 30
    r += 1

legend = [
    ("คำอธิบายสี / คอลัมน์", FILL_NOTE),
    ("เทา = คอลัมน์ key (source_key, company_code, business_key) ใช้จับคู่ record ร่วมกันทั้งสาม", FILL_KEY),
    ("เหลือง = แถวที่เกี่ยวกับ UPDATE (ข้อมูลเปลี่ยน hash ต่าง)", FILL_CHG),
    ("ส้ม = แถวที่เกี่ยวกับ DELETE (หายจาก source → มาร์ค DELETED ไม่ลบจริง)", FILL_DEL),
    ("is_active=1 คือเวอร์ชันล่าสุด, is_active=0 คือประวัติ. valid_to ว่าง = ยังมีผล", None),
    ("row_hash ย่อ 12 ตัวอักษรให้พออ่าน (ของจริงเป็น SHA2_256 32 ไบต์)", None),
]
r += 1
for text, fill in legend:
    ws3.merge_cells(start_row=r, start_column=1, end_row=r, end_column=11)
    c = ws3.cell(row=r, column=1, value=text)
    c.font = BOLD if fill == FILL_NOTE else Font(name="Calibri", size=9)
    if fill:
        c.fill = fill
    c.alignment = Alignment(vertical="center", indent=1)
    r += 1

# freeze header rows
for sheet in (ws2, ws3):
    sheet.freeze_panes = "A4"

out = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "docs", "unified_target_explained.xlsx")
wb.save(out)
print("written:", out)
