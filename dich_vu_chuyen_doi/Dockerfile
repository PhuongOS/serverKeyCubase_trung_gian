FROM python:3.10-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py chuyen_doi_bp.py ./

# CapRover goi container qua cong 80.
EXPOSE 80

# --workers 1: gioi han tan suat nam trong bo nho tien trinh.
# Thieu FIREBASE_KEY_JSON, hoac do la khoa pls-key, thi create_app() nem -> container KHONG len (co y).
# exec: gunicorn thanh PID 1, nhan SIGTERM khi redeploy (dang shell de mo rong ${PORT}).
CMD exec gunicorn --bind 0.0.0.0:${PORT:-80} \
    --workers 1 --threads 8 --timeout 30 \
    --access-logfile - --error-logfile - \
    "app:create_app()"
