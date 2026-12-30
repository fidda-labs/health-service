FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY main.py push.py report.py state.py ssh_changes.py host_common.py ./

# Группа с постоянным номером: по ней контейнер читает файлы сбора с хоста (host_common.py).
RUN addgroup --system --gid 8620 appgroup && adduser --system --ingroup appgroup appuser \
 && mkdir -p /state && chown -R appuser:appgroup /app /state

USER appuser

# Строго один процесс: отправка идёт внутри него, второй процесс удвоит её.
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8620", "--workers", "1", "--no-access-log"]
