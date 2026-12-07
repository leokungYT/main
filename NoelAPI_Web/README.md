# NoelAPI_Web

ชุดไฟล์แยกเฉพาะสำหรับรัน `web_app.py` และ `lgrgs_api` แบบ Standalone (ตัด APK, dump, `_tmp`, `_artifacts`, `.venv`, บอท emulator `bin/`/`src/`/`code/` ออกทั้งหมด) เพื่อให้ง่ายต่อการ zip และอัปขึ้น Git

## ติดตั้งครั้งแรก

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

(หรือถ้าติดตั้งใน Python หลักอยู่แล้ว: `pip install -r requirements.txt`)

## วิธีรัน

ดับเบิลคลิก `WEB.bat` หรือรัน:

```powershell
python web_app.py
```

เปิดเบราว์เซอร์ที่ `http://127.0.0.1:8770/`

## หมายเหตุ

- โฟลเดอร์ `lgrgs_api/accounts/` จะถูกสร้างอัตโนมัติตอนใช้งาน (และถูก ignore ใน `.gitignore` เพื่อความปลอดภัยของ cookie บัญชี)
- ถ้าต้องการนำบัญชีเดิมมาใช้ด้วย ให้คัดลอกไฟล์จาก `NoelAPI/NoelAPI/lgrgs_api/accounts/` มาวางใน `NoelAPI_Web/lgrgs_api/accounts/` (เฉพาะในเครื่อง)
- ระบบเดิมใน `NoelAPI/NoelAPI/` ยังคงใช้งานได้ตามปกติไม่ได้ถูกแก้ไขหรือลบ
