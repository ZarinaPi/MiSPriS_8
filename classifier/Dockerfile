FROM python:3.11-slim

# Переменные окружения
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

# Рабочая директория
WORKDIR /app/classifier

# Устанавливаем зависимости
COPY classifier/requirements.txt /tmp/requirements.txt

RUN pip install --no-cache-dir -r /tmp/requirements.txt

# Копируем Python-файлы приложения
COPY classifier/app.py ./
COPY classifier/config.py ./
COPY classifier/database.py ./
COPY classifier/bom_client.py ./

# Копируем модели
COPY classifier/models/ ./models/

# Копируем API
COPY classifier/api/ ./api/

# Создаём папку для базы данных
RUN mkdir -p instance

# Открываем порт
EXPOSE 5000

# Запускаем приложение
CMD ["python", "app.py"]