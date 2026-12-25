FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy all game files (boss + phone + shop + christmas)
COPY boss.py boss.html phone.html shop_items.py christmas.py christmas.html ./

ENV PORT=8080
ENV CHRISTMAS_PORT=8081
EXPOSE 8080 8081

CMD ["python", "boss.py"]