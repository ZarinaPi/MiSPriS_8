FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

# Рабочая директория
WORKDIR /app

# Устанавливаем зависимости
COPY bom/requirements.txt /tmp/requirements.txt

RUN pip install --no-cache-dir -r /tmp/requirements.txt

# Копируем приложение BOM и маршрутных технологий
COPY bom/ /app/bom/

# Создаём папку базы данных
RUN mkdir -p /app/bom/instance

# Открываем порт
EXPOSE 5001

# Запускаем приложение как Python-пакет
CMD ["python", "-m", "bom.app"]