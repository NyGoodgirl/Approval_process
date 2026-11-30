/* =============================================================================
   Approval Card — Azure SQL schema (production-minded)
   -----------------------------------------------------------------------------
   รันทั้งไฟล์ได้ (DBeaver: Alt+X / sqlcmd / apply_schema.py)

   ⚠️ ขอบเขตของสคริปต์นี้ = "สร้างใหม่บน DB เปล่า"
      - CREATE TABLE อยู่ใน IF OBJECT_ID(...) IS NULL -> รันเฉพาะตอน "ยังไม่มีตาราง"
      - index/CHECK แยก IF-exists -> รันซ้ำบน DB ที่สร้างด้วยสคริปต์ "เวอร์ชันนี้" ได้
      - สคริปต์นี้ "ไม่ migrate" ตารางเวอร์ชันเก่า (v1) ที่โครงต่างไป.
        คอลัมน์ใหม่ (cycle_id, card_version, received_at, error_message,
        retry_count) และ collation CS_AS ถูกกำหนดใน CREATE TABLE เท่านั้น
        -> ถ้ามีตาราง v1 อยู่แล้ว index/CHECK ที่อ้างคอลัมน์ใหม่จะ error.

   ถ้าเคยรันเวอร์ชันเก่าไปแล้ว เลือกทางใดทางหนึ่ง:
      (ก) POC ไม่มีข้อมูลสำคัญ -> drop ทิ้งแล้วรันใหม่ (ดู block "RESET" ด้านล่าง
          ที่ comment ไว้ — เปิดใช้เองเมื่อแน่ใจว่าลบได้)
      (ข) ต้องเก็บข้อมูล -> เขียน migration script แยก (ADD COLUMN ทีละตัว,
          DROP/CREATE constraint+index ชื่อเดิม, เปลี่ยน collation ของ PK columns)

   ชนิดข้อมูล (Delta -> Azure SQL):
     STRING -> NVARCHAR(n) · TIMESTAMP -> DATETIME2(3) (UTC) · BIGINT/INT คงเดิม · BOOLEAN -> BIT

   เรื่องที่ตั้งใจออกแบบสำหรับ Azure SQL (ไม่เหมือน Delta):
   1) Collation CS_AS บน key columns ที่เทียบตรงตัว (routing_value/source_key/
      request_id/cycle_id/event_id) — กันต่างแค่ตัวพิมพ์ 'AB01' != 'ab01'.
      ⚠️ CS_AS "ไม่" กัน trailing space — SQL Server เทียบ string แบบเติม space
      ท้ายให้ยาวเท่ากันเสมอ 'A' == 'A ' ทุก collation. จึงเพิ่ม CHECK (col = RTRIM(col))
      บน key columns ด้วย + data layer ต้อง TRIM ก่อนเก็บ/ก่อน lookup.
   2) optimistic concurrency กัน race callback/expire ด้วย conditional UPDATE
      (data layer: UPDATE ... WHERE status/card_version ตรง + เช็ค @@ROWCOUNT)
   3) audit มี cycle_id + card_version — ผูก event กลับหา status แถวถูก cycle + stale-card
   4) CHECK/constraint แยกเช็คทีละตัว (sys.*) — รันซ้ำบนโครงเวอร์ชันเดียวกันได้
   5) NOT NULL + DEFAULT บน audit/updated_at/resend_count/received_at
      ⚠️ DEFAULT ทำงานเฉพาะตอน INSERT — ตอน UPDATE แอปต้อง set updated_at เอง
   6) CHECK ISJSON(...) บนคอลัมน์ JSON — กันข้อมูลเสีย
      ⚠️ data layer ต้องเขียน context_json เป็น JSON ที่ valid

   ⚠️ FUTURE (production, เพิ่มทีหลังได้ไม่ต้องรื้อข้อมูล):
      - routing_rule / source_registry ควรเป็น SYSTEM_VERSIONED temporal table
        เพื่อย้อนดูได้ว่า "ณ เวลาส่งการ์ด กติกา/approver เป็นอย่างไร"
      - ยังไม่เปิดใน POC
   ============================================================================= */

-- -----------------------------------------------------------------------------
-- session settings (จำเป็นต่อ filtered index)
-- filtered index (IX_status_pending_expiry) ต้องการ QUOTED_IDENTIFIER ON.
-- ODBC driver/pyodbc ตั้ง ON ให้อยู่แล้ว แต่ sqlcmd โหมด ODBC ตั้ง OFF เป็น default
-- (ต้อง sqlcmd -I). ใส่ SET ที่ต้นไฟล์เพื่อให้ชัวร์ทุก client โดยไม่ต้องพึ่ง flag.
-- -----------------------------------------------------------------------------
SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO

-- -----------------------------------------------------------------------------
-- RESET (optional) — เปิด block นี้เองเมื่อแน่ใจว่า DB เป็น POC ลบข้อมูลได้
-- ใช้เมื่อ "เคยรันเวอร์ชันเก่า" แล้วอยากเริ่มสะอาด. ลบตามลำดับ FK (child ก่อน).
-- -----------------------------------------------------------------------------
-- DROP TABLE IF EXISTS [approval].[target_field_map];
-- DROP TABLE IF EXISTS [approval].[routing_rule];
-- DROP TABLE IF EXISTS [approval].[source_registry];
-- DROP TABLE IF EXISTS [approval].[approval_log];
-- DROP TABLE IF EXISTS [approval].[approval_status];
-- GO

-- -----------------------------------------------------------------------------
-- 0) schema container
-- -----------------------------------------------------------------------------
IF NOT EXISTS (SELECT 1 FROM sys.schemas WHERE name = N'approval')
    EXEC(N'CREATE SCHEMA [approval]');
GO

-- =============================================================================
-- 1) approval_status  — ศูนย์กลาง state machine
-- =============================================================================
IF OBJECT_ID(N'[approval].[approval_status]', N'U') IS NULL
BEGIN
    CREATE TABLE [approval].[approval_status] (
        cycle_id            NVARCHAR(64)   COLLATE Latin1_General_100_CS_AS  NOT NULL,
        request_id          NVARCHAR(128)  COLLATE Latin1_General_100_CS_AS  NOT NULL,
        source_system       NVARCHAR(16)    NOT NULL,
        status              NVARCHAR(32)    NOT NULL,
        card_version        INT             NOT NULL,
        event_id            NVARCHAR(128)   NULL,
        notified_at     DATETIME2(3)    NULL,
        expires_at      DATETIME2(3)    NULL,
        responded_at    DATETIME2(3)    NULL,
        responded_by        NVARCHAR(256)   NULL,
        record_count        BIGINT          NULL,
        target_table        NVARCHAR(256)   NULL,
        source_key          NVARCHAR(128)  COLLATE Latin1_General_100_CS_AS  NULL,
        routing_value       NVARCHAR(256)  COLLATE Latin1_General_100_CS_AS  NULL,
        source_table        NVARCHAR(256)   NULL,
        resend_count        INT             NOT NULL CONSTRAINT DF_status_resend_count DEFAULT (0),
        responder_role      NVARCHAR(16)    NULL,  -- OWNER / ADMIN — ใครเป็นคนกดจริง
        waiting             NVARCHAR(256)   NULL,  -- PENDING: การ์ดส่งไปรอใคร (snapshot; NULL เมื่อจบแล้ว)
        action              NVARCHAR(16)    NULL,  -- SENT / RESEND / EXPIRED / RESPONDED (ดู migrate_action.sql)
        sent_to             NVARCHAR(32)    NULL,  -- ผู้รับที่ PA รับการ์ดใบล่าสุดจริง OWNER,ADMIN / OWNER / ADMIN (NULL = ไม่ได้ส่ง; migrate_status_sent_to_older_cycle.sql)
        company_name        NVARCHAR(256)   NULL,  -- ชื่อบริษัท (เติมตอนส่งการ์ดจาก routing_rule; migrate_company_name.sql)
        loaded_at       DATETIME2(3)    NULL,      -- เวลาที่ scan/merge โหลดเข้า target (target_hr_position.sql)
        load_status         NVARCHAR(32)    NULL,  -- LOADED / FAILED / SKIPPED_EMPTY_SOURCE / SUPERSEDED / SKIPPED_OLDER_CYCLE (NULL = ยังไม่ถึงรอบโหลด)
        updated_at      DATETIME2(3)    NOT NULL CONSTRAINT DF_status_updated_at DEFAULT (DATEADD(HOUR,7,SYSUTCDATETIME())),
        CONSTRAINT PK_approval_status PRIMARY KEY (cycle_id, request_id)
    );
END
GO

-- index: flow4 (expire) หา PENDING ที่หมดอายุ -> filtered บน expires_at
--   (cycle_id/request_id = clustered key ติดมาอยู่แล้ว ไม่ต้อง INCLUDE ซ้ำ)
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_status_pending_expiry'
               AND object_id = OBJECT_ID(N'[approval].[approval_status]'))
    CREATE INDEX IX_status_pending_expiry
        ON [approval].[approval_status] (expires_at)
        INCLUDE (card_version, source_key, routing_value)
        WHERE status = 'PENDING';
GO
-- index: scan (list_loadable) APPROVED ที่ responded_at < cutoff -> composite key
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_status_loadable'
               AND object_id = OBJECT_ID(N'[approval].[approval_status]'))
    CREATE INDEX IX_status_loadable
        ON [approval].[approval_status] (status, responded_at)
        INCLUDE (target_table, source_key, routing_value);
GO
-- unique: 1 company = 1 การ์ด/รอบ ที่ชั้น DB (migrate_unique_card_per_company.sql)
--   PK คือ (cycle_id, request_id) ซึ่งไม่มี company; request_id เป็น free-form จึงต้องมี index นี้กันการ์ดซ้ำ
--   filtered: ครอบเฉพาะแถวที่มี source_key และ routing_value (ต้อง QUOTED_IDENTIFIER ON ตามที่ตั้งไว้ต้นไฟล์)
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'UX_status_one_card_per_company'
               AND object_id = OBJECT_ID(N'[approval].[approval_status]'))
    CREATE UNIQUE INDEX UX_status_one_card_per_company
        ON [approval].[approval_status] (cycle_id, source_key, routing_value)
        WHERE source_key IS NOT NULL AND routing_value IS NOT NULL;
GO

-- =============================================================================
-- 2) approval_log  — idempotency + audit ของ callback
--    1 แถว = 1 event_id ; cycle_id + card_version เพื่อ trace + stale-card
-- =============================================================================
IF OBJECT_ID(N'[approval].[approval_log]', N'U') IS NULL
BEGIN
    CREATE TABLE [approval].[approval_log] (
        event_id            NVARCHAR(128)  COLLATE Latin1_General_100_CS_AS  NOT NULL,
        request_id          NVARCHAR(128)  COLLATE Latin1_General_100_CS_AS  NOT NULL,
        cycle_id            NVARCHAR(64)   COLLATE Latin1_General_100_CS_AS  NOT NULL,
        card_version        INT             NOT NULL,
        decision            NVARCHAR(16)    NOT NULL,
        responded_by        NVARCHAR(256)   NOT NULL,
        responded_at    DATETIME2(3)    NOT NULL,  -- เวลาที่ "ผู้ใช้กด" (จาก callback)
        received_at     DATETIME2(3)    NOT NULL CONSTRAINT DF_log_received_at DEFAULT (DATEADD(HOUR,7,SYSUTCDATETIME())),
        source_key          NVARCHAR(128)  COLLATE Latin1_General_100_CS_AS  NULL,
        routing_value       NVARCHAR(256)  COLLATE Latin1_General_100_CS_AS  NULL,
        processing_status   NVARCHAR(32)    NOT NULL,  -- PROCESSING/COMPLETED/FAILED/IGNORED (claim→PROCESSING, complete→COMPLETED, fail→FAILED, ignore→IGNORED)
        processed_at    DATETIME2(3)    NULL,
        error_type          NVARCHAR(200)   NULL,   -- ชื่อ exception class ตอน FAILED
        retry_count         INT             NOT NULL CONSTRAINT DF_log_retry_count DEFAULT (0),
        responder_role      NVARCHAR(16)    NULL,  -- OWNER / ADMIN — กดในฐานะอะไร (ของ event นี้)
        acted_on_behalf_of  NVARCHAR(256)   NULL,  -- ถ้า ADMIN กดแทน: UPN ของ owner ที่ถูกกดแทน
        CONSTRAINT PK_approval_log PRIMARY KEY (event_id)
    );
END
GO

-- index: trace callback กลับหา status แถว (cycle_id, request_id)
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_log_cycle_request'
               AND object_id = OBJECT_ID(N'[approval].[approval_log]'))
    CREATE INDEX IX_log_cycle_request
        ON [approval].[approval_log] (cycle_id, request_id)
        INCLUDE (card_version, decision, processing_status);
GO

-- =============================================================================
-- 3) source_registry  — 1 แถว/source : table ไหน route ด้วยคอลัมน์ไหน
-- =============================================================================
IF OBJECT_ID(N'[approval].[source_registry]', N'U') IS NULL
BEGIN
    CREATE TABLE [approval].[source_registry] (
        source_key      NVARCHAR(128)  COLLATE Latin1_General_100_CS_AS  NOT NULL,
        source_system   NVARCHAR(16)    NOT NULL,   -- NON_SAP / SAP
        source_table    NVARCHAR(256)   NOT NULL,
        staging_table   NVARCHAR(256)   NULL,
        routing_col     NVARCHAR(128)   NOT NULL,   -- คอลัมน์ที่ตัดสินเส้นทาง (เช่น company_code)
        id_col          NVARCHAR(128)   NOT NULL,   -- business key
        approval_type   NVARCHAR(64)    NULL,       -- เช่น FINANCE / HR
        active          BIT             NOT NULL CONSTRAINT DF_reg_active DEFAULT (1),
        updated_at  DATETIME2(3)    NOT NULL CONSTRAINT DF_reg_updated_at DEFAULT (DATEADD(HOUR,7,SYSUTCDATETIME())),
        CONSTRAINT PK_source_registry PRIMARY KEY (source_key)
    );
END
GO

-- =============================================================================
-- 4) routing_rule  — 1 แถว/(source_key, routing_value) : approver + target
--    routing_value เป็น CS_AS -> 'AB01' กับ 'ab01' เป็นคนละแถว (ตรงกับ Delta)
--
--    ⚠️ OPEN QUESTION (รอ requirement production):
--    - approver_object_id ยัง NULL ได้ (POC seed ง่าย). production ควร NOT NULL และ
--      ใช้ object_id เป็นตัวยืนยันหลักตอน callback (UPN เปลี่ยนได้เมื่อ rename/เปลี่ยนโดเมน).
--      ตอนนี้ data layer จะบังคับ: "ถ้าจะ auth -> ต้องมี object_id" (เช็คใน code).
--    - PK (source_key, routing_value) = 1 approver/บริษัท. ถ้าต้อง multi-approver /
--      two-person rule / ลำดับขั้น -> แตกตาราง approver แยก. ยังไม่ทำใน POC แต่ไม่ปิดทาง.
-- =============================================================================
IF OBJECT_ID(N'[approval].[routing_rule]', N'U') IS NULL
BEGIN
    CREATE TABLE [approval].[routing_rule] (
        source_key          NVARCHAR(128)  COLLATE Latin1_General_100_CS_AS  NOT NULL,
        routing_value       NVARCHAR(256)  COLLATE Latin1_General_100_CS_AS  NOT NULL,
        approver_upn        NVARCHAR(256)   NOT NULL,
        approver_object_id  NVARCHAR(64)    NULL,      -- Entra object id (GUID)
        admin_upn           NVARCHAR(256)   NULL,      -- admin กดแทนได้ (ใครกดก่อนชนะ)
        admin_object_id     NVARCHAR(64)    NULL,      -- Entra object id ของ admin (authz ตอนกดแทน)
        target_table        NVARCHAR(256)   NOT NULL,
        active              BIT             NOT NULL CONSTRAINT DF_rule_active DEFAULT (1),
        company_name        NVARCHAR(256)   NULL,      -- ชื่อบริษัทเต็ม (migrate_company_name.sql)
        company_short_name  NVARCHAR(128)   NULL,      -- ชื่อย่อ
        source_system       NVARCHAR(16)    NULL,      -- SAP / NON_SAP ต่อบริษัท (NULL = ใช้ของ source_registry)
        updated_at      DATETIME2(3)    NOT NULL CONSTRAINT DF_rule_updated_at DEFAULT (DATEADD(HOUR,7,SYSUTCDATETIME())),
        CONSTRAINT PK_routing_rule PRIMARY KEY (source_key, routing_value),
        CONSTRAINT FK_rule_source_key FOREIGN KEY (source_key)
            REFERENCES [approval].[source_registry] (source_key)
    );
END
GO

-- =============================================================================
-- 4b) routing_rule_history — ประวัติการเปลี่ยน owner/admin (migrate_routing_rule_history.sql)
--     sync_routing_from_sharepoint.py เขียนแถวทุกครั้งที่ routing_rule ถูกเพิ่ม/แก้/ปิด
--     append-only (ไม่ UPDATE/DELETE); ไม่มี FK เพื่อให้ประวัติอยู่ต่อแม้ rule ถูกลบ
-- =============================================================================
IF OBJECT_ID(N'[approval].[routing_rule_history]', N'U') IS NULL
BEGIN
    CREATE TABLE [approval].[routing_rule_history] (
        history_id        BIGINT IDENTITY(1,1) NOT NULL,
        source_key        NVARCHAR(128)  COLLATE Latin1_General_100_CS_AS NOT NULL,
        routing_value     NVARCHAR(256)  COLLATE Latin1_General_100_CS_AS NOT NULL,
        change_type       NVARCHAR(16)   NOT NULL,   -- INSERT / UPDATE / DEACTIVATE
        old_approver_upn  NVARCHAR(256)  NULL,
        new_approver_upn  NVARCHAR(256)  NULL,
        old_admin_upn     NVARCHAR(256)  NULL,
        new_admin_upn     NVARCHAR(256)  NULL,
        old_active        BIT            NULL,
        new_active        BIT            NULL,
        changed_by        NVARCHAR(256)  NULL,       -- SharePoint "Modified By" ของแถวใน List
        sp_item_id        NVARCHAR(32)   NULL,       -- id ของแถวใน SharePoint List
        synced_at         DATETIME2(3)   NOT NULL
            CONSTRAINT DF_rrh_synced_at DEFAULT (DATEADD(HOUR,7,SYSUTCDATETIME())),
        CONSTRAINT PK_routing_rule_history PRIMARY KEY (history_id),
        CONSTRAINT CK_rrh_change_type CHECK (change_type IN ('INSERT','UPDATE','DEACTIVATE'))
    );
END
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_rrh_scope'
               AND object_id = OBJECT_ID(N'[approval].[routing_rule_history]'))
    CREATE INDEX IX_rrh_scope
        ON [approval].[routing_rule_history] (source_key, routing_value, synced_at DESC);
GO

-- =============================================================================
-- 5) target_field_map  — map คอลัมน์ source -> target
--    UNIQUE (source_key, target_column) กัน 2 source column ลง target column เดียว
--
--    ⚠️ OPEN QUESTION (ยืนยันก่อนทำ scan/load):
--    field map ผูกที่ระดับ source_key (สมมติ: ทุก routing_value ไป target โครงเหมือนกัน).
--    ถ้าแต่ละบริษัทมี target โครงต่างกัน -> ย้าย map ไปผูกกับ target. เลื่อนได้
--    (field map ใช้ตอน scan เท่านั้น ยังไม่อยู่ใน POC แรก).
--    ⚠️ business key: data layer ยึด is_business_key เป็นแหล่งจริง + validate กับ id_col.
-- =============================================================================
IF OBJECT_ID(N'[approval].[target_field_map]', N'U') IS NULL
BEGIN
    CREATE TABLE [approval].[target_field_map] (
        source_key      NVARCHAR(128)  COLLATE Latin1_General_100_CS_AS  NOT NULL,
        source_column   NVARCHAR(128)   NOT NULL,
        target_column   NVARCHAR(128)   NOT NULL,
        is_business_key BIT             NOT NULL CONSTRAINT DF_fmap_bk DEFAULT (0),
        CONSTRAINT PK_target_field_map PRIMARY KEY (source_key, source_column),
        CONSTRAINT UQ_fmap_target_column UNIQUE (source_key, target_column),
        CONSTRAINT FK_fmap_source_key FOREIGN KEY (source_key)
            REFERENCES [approval].[source_registry] (source_key)
    );
END
GO

-- =============================================================================
-- 5b) scan_load_log — audit ของ merge / closure / snapshot (target_hr_position.sql +
--     migrate_scan_load_log_collation.sql + migrate_drop_unused_log_columns.sql รวมเป็นรูปปัจจุบัน)
--     1 แถว = 1 การทำงาน (merge/closure 1 คู่ source+company หรือ snapshot 1 ระบบ)
--     company_code/source_key เป็น CS_AS เพื่อ join กับ ops.source_load_status ได้
--     ไม่มี load_batch_key (ถอดแล้ว) และไม่มี FK (ประวัติต้องอยู่ต่อแม้ config ถูกลบ)
-- =============================================================================
IF OBJECT_ID(N'[approval].[scan_load_log]', N'U') IS NULL
BEGIN
    CREATE TABLE [approval].[scan_load_log] (
        log_id          BIGINT         IDENTITY(1,1) NOT NULL,
        run_id          NVARCHAR(64)    NOT NULL,   -- unified:<cycle> / snapshot:<cycle>
        cycle_id        NVARCHAR(64)    NOT NULL,
        request_id      NVARCHAR(128)   NOT NULL,   -- request ของการ์ด (merge) หรือชื่อตาราง snapshot
        company_code    NVARCHAR(64)    COLLATE Latin1_General_100_CS_AS NULL,
        source_key      NVARCHAR(128)   COLLATE Latin1_General_100_CS_AS NULL,
        result          NVARCHAR(32)    NOT NULL,   -- ดู CK_scan_load_log_result
        source_count    INT             NULL,       -- จำนวนแถวใน snapshot ที่ merge
        active_before   INT             NULL,       -- ACTIVE ใน target ก่อนโหลด
        inserted_count  INT             NOT NULL CONSTRAINT DF_sll_ins DEFAULT (0),
        updated_count   INT             NOT NULL CONSTRAINT DF_sll_upd DEFAULT (0),
        deleted_count   INT             NOT NULL CONSTRAINT DF_sll_del DEFAULT (0),
        nochange_count  INT             NOT NULL CONSTRAINT DF_sll_noc DEFAULT (0),
        dry_run         BIT             NOT NULL CONSTRAINT DF_sll_dry DEFAULT (0),
        post_snapshot   BIT             NOT NULL CONSTRAINT DF_sll_post_snap DEFAULT (0), -- merge หลัง snapshot รายเดือนของรอบถูกสร้างแล้ว
        error_message   NVARCHAR(2000)  NULL,
        source_as_of    DATETIME2(3)    NULL,       -- MAX(_load_at) ของ snapshot ที่ merge
        started_at      DATETIME2(3)    NOT NULL,
        finished_at     DATETIME2(3)    NOT NULL CONSTRAINT DF_sll_fin DEFAULT (DATEADD(HOUR,7,SYSUTCDATETIME())),
        CONSTRAINT PK_scan_load_log PRIMARY KEY (log_id)
    );
END
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_scan_load_log_cycle'
               AND object_id = OBJECT_ID(N'[approval].[scan_load_log]'))
    CREATE INDEX IX_scan_load_log_cycle
        ON [approval].[scan_load_log] (cycle_id, finished_at)
        INCLUDE (request_id, company_code, result,
                 inserted_count, updated_count, deleted_count);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_scan_load_log_run'
               AND object_id = OBJECT_ID(N'[approval].[scan_load_log]'))
    CREATE INDEX IX_scan_load_log_run
        ON [approval].[scan_load_log] (run_id);
GO
-- snapshot guard หาผลล่าสุดต่อ (source_key, company_code)
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_scan_load_log_src_comp'
               AND object_id = OBJECT_ID(N'[approval].[scan_load_log]'))
    CREATE INDEX IX_scan_load_log_src_comp
        ON [approval].[scan_load_log] (source_key, company_code, log_id)
        INCLUDE (result, cycle_id);
GO

-- =============================================================================
-- 6) CHECK constraints — แยกเช็คทีละตัว (รันซ้ำได้บนโครงเวอร์ชันนี้)
--    ชื่อ constraint ใส่ชื่อตารางกำกับ — กันชนเมื่อมีตารางเพิ่มใน schema
-- =============================================================================

-- หมายเหตุ: เช็ค name + parent_object_id คู่กัน (ชื่อ constraint unique แค่ระดับ
-- schema object ไม่ใช่ทั้ง DB) -> กันข้ามเงียบถ้า schema อื่นมี constraint ชื่อซ้ำ

-- approval_status
IF NOT EXISTS (SELECT 1 FROM sys.check_constraints
               WHERE name = N'CK_approval_status_status'
                 AND parent_object_id = OBJECT_ID(N'[approval].[approval_status]'))
    ALTER TABLE [approval].[approval_status]
        ADD CONSTRAINT CK_approval_status_status CHECK (status IN (
            'PENDING','APPROVED','REJECTED','EXPIRED'));
GO
IF NOT EXISTS (SELECT 1 FROM sys.check_constraints
               WHERE name = N'CK_approval_status_source_system'
                 AND parent_object_id = OBJECT_ID(N'[approval].[approval_status]'))
    ALTER TABLE [approval].[approval_status]
        ADD CONSTRAINT CK_approval_status_source_system CHECK (source_system IN ('NON_SAP','SAP'));
GO
IF NOT EXISTS (SELECT 1 FROM sys.check_constraints
               WHERE name = N'CK_approval_status_card_version'
                 AND parent_object_id = OBJECT_ID(N'[approval].[approval_status]'))
    ALTER TABLE [approval].[approval_status]
        ADD CONSTRAINT CK_approval_status_card_version CHECK (card_version >= 1);
GO
IF NOT EXISTS (SELECT 1 FROM sys.check_constraints
               WHERE name = N'CK_approval_status_record_count'
                 AND parent_object_id = OBJECT_ID(N'[approval].[approval_status]'))
    ALTER TABLE [approval].[approval_status]
        ADD CONSTRAINT CK_approval_status_record_count CHECK (record_count IS NULL OR record_count >= 0);
GO
-- หมายเหตุ: applied_scd2_keys (legacy Databricks) ถูก deprecate/drop แล้ว
--   (ดู sql/migrate_drop_applied_scd2_keys.sql). load_batch_key ของ approval_status ก็ถอดแล้ว
--   (sql/migrate_drop_comment_apptype_batchkey.sql) — batch key อยู่ที่ non_sap_target เท่านั้น
-- กัน trailing space บน key (CS_AS ไม่กันให้ — SQL Server pad space ตอนเทียบ)
-- ⚠️ ต้องใช้ DATALENGTH (นับ byte จริง รวม space ท้าย) ไม่ใช่ '=' เพราะ
--    'A ' = RTRIM('A ') เป็น TRUE เสมอ (pad space) -> constraint แบบ '=' ไร้ผล
IF NOT EXISTS (SELECT 1 FROM sys.check_constraints
               WHERE name = N'CK_approval_status_key_notrail'
                 AND parent_object_id = OBJECT_ID(N'[approval].[approval_status]'))
    ALTER TABLE [approval].[approval_status]
        ADD CONSTRAINT CK_approval_status_key_notrail
            CHECK (DATALENGTH(cycle_id) = DATALENGTH(RTRIM(cycle_id))
                   AND DATALENGTH(request_id) = DATALENGTH(RTRIM(request_id))
                   AND (source_key IS NULL OR DATALENGTH(source_key) = DATALENGTH(RTRIM(source_key)))
                   AND (routing_value IS NULL OR DATALENGTH(routing_value) = DATALENGTH(RTRIM(routing_value))));
GO
IF NOT EXISTS (SELECT 1 FROM sys.check_constraints
               WHERE name = N'CK_approval_status_responder_role'
                 AND parent_object_id = OBJECT_ID(N'[approval].[approval_status]'))
    ALTER TABLE [approval].[approval_status]
        ADD CONSTRAINT CK_approval_status_responder_role
            CHECK (responder_role IS NULL OR responder_role IN ('OWNER','ADMIN'));
GO
IF NOT EXISTS (SELECT 1 FROM sys.check_constraints
               WHERE name = N'CK_approval_status_action'
                 AND parent_object_id = OBJECT_ID(N'[approval].[approval_status]'))
    ALTER TABLE [approval].[approval_status]
        ADD CONSTRAINT CK_approval_status_action
            CHECK (action IS NULL OR action IN ('SENT','RESEND','EXPIRED','RESPONDED'));
GO
IF NOT EXISTS (SELECT 1 FROM sys.check_constraints
               WHERE name = N'CK_approval_status_sent_to'
                 AND parent_object_id = OBJECT_ID(N'[approval].[approval_status]'))
    ALTER TABLE [approval].[approval_status]
        ADD CONSTRAINT CK_approval_status_sent_to
            CHECK (sent_to IS NULL OR sent_to IN ('OWNER,ADMIN','OWNER','ADMIN'));
GO

IF NOT EXISTS (SELECT 1 FROM sys.check_constraints
               WHERE name = N'CK_approval_status_load_status'
                 AND parent_object_id = OBJECT_ID(N'[approval].[approval_status]'))
    ALTER TABLE [approval].[approval_status]
        ADD CONSTRAINT CK_approval_status_load_status
            CHECK (load_status IS NULL OR load_status IN
                   ('LOADED','FAILED','SKIPPED_EMPTY_SOURCE','SUPERSEDED','SKIPPED_OLDER_CYCLE'));
GO

-- scan_load_log — ค่า result ที่ flow ปัจจุบันเขียนจริง (merge/closure + snapshot)
--   FAILED_* เขียนเป็น 'FAILED[_]%' เพราะ '_' ใน LIKE เป็น wildcard ต้อง escape
--   (BAD_CONFIG/DRY_RUN ถอดแล้ว: migrate_scan_load_log_result_drop_badcfg_dryrun.sql)
IF NOT EXISTS (SELECT 1 FROM sys.check_constraints
               WHERE name = N'CK_scan_load_log_result'
                 AND parent_object_id = OBJECT_ID(N'[approval].[scan_load_log]'))
    ALTER TABLE [approval].[scan_load_log]
        ADD CONSTRAINT CK_scan_load_log_result CHECK (
            result IN ('LOADED','SKIPPED_EMPTY_SOURCE','NO_CONFIG',
                       'SNAPSHOT','SNAPSHOT_SKIPPED','SNAPSHOT_BLOCKED','SNAPSHOT_FAILED',
                       'REJECTED_OLDER_CYCLE','FAILED_DQ','CLOSED')
            OR result LIKE 'FAILED[_]%'
        );
GO

-- approval_log
IF NOT EXISTS (SELECT 1 FROM sys.check_constraints
               WHERE name = N'CK_approval_log_decision'
                 AND parent_object_id = OBJECT_ID(N'[approval].[approval_log]'))
    ALTER TABLE [approval].[approval_log]
        ADD CONSTRAINT CK_approval_log_decision CHECK (decision IN ('APPROVE','REJECT'));
GO
IF NOT EXISTS (SELECT 1 FROM sys.check_constraints
               WHERE name = N'CK_approval_log_proc_status'
                 AND parent_object_id = OBJECT_ID(N'[approval].[approval_log]'))
    ALTER TABLE [approval].[approval_log]
        ADD CONSTRAINT CK_approval_log_proc_status CHECK (processing_status IN
            ('PROCESSING','COMPLETED','FAILED','IGNORED'));
GO
IF NOT EXISTS (SELECT 1 FROM sys.check_constraints
               WHERE name = N'CK_approval_log_card_version'
                 AND parent_object_id = OBJECT_ID(N'[approval].[approval_log]'))
    ALTER TABLE [approval].[approval_log]
        ADD CONSTRAINT CK_approval_log_card_version CHECK (card_version >= 1);
GO
IF NOT EXISTS (SELECT 1 FROM sys.check_constraints
               WHERE name = N'CK_approval_log_retry_count'
                 AND parent_object_id = OBJECT_ID(N'[approval].[approval_log]'))
    ALTER TABLE [approval].[approval_log]
        ADD CONSTRAINT CK_approval_log_retry_count CHECK (retry_count >= 0);
GO
IF NOT EXISTS (SELECT 1 FROM sys.check_constraints
               WHERE name = N'CK_approval_log_key_notrail'
                 AND parent_object_id = OBJECT_ID(N'[approval].[approval_log]'))
    ALTER TABLE [approval].[approval_log]
        ADD CONSTRAINT CK_approval_log_key_notrail
            CHECK (DATALENGTH(event_id) = DATALENGTH(RTRIM(event_id))
                   AND DATALENGTH(request_id) = DATALENGTH(RTRIM(request_id))
                   AND DATALENGTH(cycle_id) = DATALENGTH(RTRIM(cycle_id)));
GO
IF NOT EXISTS (SELECT 1 FROM sys.check_constraints
               WHERE name = N'CK_approval_log_responder_role'
                 AND parent_object_id = OBJECT_ID(N'[approval].[approval_log]'))
    ALTER TABLE [approval].[approval_log]
        ADD CONSTRAINT CK_approval_log_responder_role
            CHECK (responder_role IS NULL OR responder_role IN ('OWNER','ADMIN'));
GO

-- source_registry
IF NOT EXISTS (SELECT 1 FROM sys.check_constraints
               WHERE name = N'CK_source_registry_source_system'
                 AND parent_object_id = OBJECT_ID(N'[approval].[source_registry]'))
    ALTER TABLE [approval].[source_registry]
        ADD CONSTRAINT CK_source_registry_source_system CHECK (source_system IN ('NON_SAP','SAP'));
GO
IF NOT EXISTS (SELECT 1 FROM sys.check_constraints
               WHERE name = N'CK_source_registry_key_notrail'
                 AND parent_object_id = OBJECT_ID(N'[approval].[source_registry]'))
    ALTER TABLE [approval].[source_registry]
        ADD CONSTRAINT CK_source_registry_key_notrail
            CHECK (DATALENGTH(source_key) = DATALENGTH(RTRIM(source_key)));
GO

-- routing_rule
IF NOT EXISTS (SELECT 1 FROM sys.check_constraints
               WHERE name = N'CK_routing_rule_source_system'
                 AND parent_object_id = OBJECT_ID(N'[approval].[routing_rule]'))
    ALTER TABLE [approval].[routing_rule]
        ADD CONSTRAINT CK_routing_rule_source_system
            CHECK (source_system IS NULL OR source_system IN ('NON_SAP','SAP'));
GO

-- routing_rule / target_field_map — กัน trailing space บน key
IF NOT EXISTS (SELECT 1 FROM sys.check_constraints
               WHERE name = N'CK_routing_rule_key_notrail'
                 AND parent_object_id = OBJECT_ID(N'[approval].[routing_rule]'))
    ALTER TABLE [approval].[routing_rule]
        ADD CONSTRAINT CK_routing_rule_key_notrail
            CHECK (DATALENGTH(source_key) = DATALENGTH(RTRIM(source_key))
                   AND DATALENGTH(routing_value) = DATALENGTH(RTRIM(routing_value)));
GO
IF NOT EXISTS (SELECT 1 FROM sys.check_constraints
               WHERE name = N'CK_target_field_map_key_notrail'
                 AND parent_object_id = OBJECT_ID(N'[approval].[target_field_map]'))
    ALTER TABLE [approval].[target_field_map]
        ADD CONSTRAINT CK_target_field_map_key_notrail
            CHECK (DATALENGTH(source_key) = DATALENGTH(RTRIM(source_key))
                   AND DATALENGTH(source_column) = DATALENGTH(RTRIM(source_column)));
GO

PRINT 'Approval schema created / verified on Azure SQL (production-minded).';
GO
