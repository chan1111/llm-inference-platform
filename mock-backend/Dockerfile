FROM python:3.12-slim
WORKDIR /app
COPY mock-backend/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt
COPY mock-backend/app.py /app/app.py
EXPOSE 9000
CMD ["python", "app.py"]
