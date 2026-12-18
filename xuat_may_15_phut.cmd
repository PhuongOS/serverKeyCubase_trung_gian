@echo off
rem Lich "Xuat may chuyen doi LPS 15 phut": chi chep pls-key/active -> may/, KHONG sao luu (sao luu C0 do lich 07:00 lam).
rem Ly do: key vua kich hoat / doi may truoc day phai cho toi 07:00 hom sau -> dich vu tra 403, app khong hien hop dang ky.
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
echo ===== %date% %time% (15 phut) >> backups\xuat-may.log
"C:\Program Files\Python312\python.exe" chuyen_doi.py xuat-may --that >> backups\xuat-may.log 2>&1
