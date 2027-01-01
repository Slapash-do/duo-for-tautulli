FROM python:3.12-slim
LABEL org.opencontainers.image.title="Duo for Tautulli" org.opencontainers.image.version="1.0.0"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
VOLUME /data
EXPOSE 8585
HEALTHCHECK --interval=60s --timeout=5s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8585/health')"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8585", "--proxy-headers"]
