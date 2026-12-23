FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY boss.py boss.html phone.html shop_items.py ./
ENV PORT=8080
EXPOSE 8080
CMD ["python", "boss.py"]