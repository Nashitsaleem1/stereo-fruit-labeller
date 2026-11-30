# Optional: run the tool in a container (see DEPLOY.md, option B). Data lives in a volume at /data.
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py agreement.py batches.py manage.py serve.py ./
COPY static ./static
ENV LABELTOOL_DATA=/data LABELTOOL_SECURE_COOKIE=1 LABELTOOL_BEHIND_PROXY=1
RUN useradd --create-home labeltool && mkdir -p /data && chown labeltool /data
USER labeltool
EXPOSE 8000
CMD ["python", "serve.py", "--host", "0.0.0.0", "--port", "8000"]
