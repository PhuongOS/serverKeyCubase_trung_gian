@echo off
rem Lich "Xuat may chuyen doi LPS" (Task Scheduler) goi tep nay moi ngay - xem KE-HOACH-CHUYEN-DOI-LPS.md.
rem Sao luu truoc (C0), roi chep pls-key/active -> may/ o DB chuyen doi. Log: backups\xuat-may.log
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
echo ===== %date% %time% >> backups\xuat-may.log
"C:\Program Files\Python312\python.exe" chuyen_doi.py sao-luu >> backups\xuat-may.log 2>&1 || exit /b 1
"C:\Program Files\Python312\python.exe" chuyen_doi.py xuat-may --that >> backups\xuat-may.log 2>&1
