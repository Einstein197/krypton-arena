FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY island.py island.html phone.html ./
ENV PORT=8080
EXPOSE 8080
CMD ["python", "island.py"]