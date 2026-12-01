FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY server.py scout_sites.py courses.txt ./

# Notes and the page cache live on the persistent volume mounted at /data.
ENV NOTES_FILE=/data/bentley_notes.json \
    SCOUT_CACHE_DIR=/data/.cache \
    MCP_TRANSPORT=streamable-http \
    HOST=0.0.0.0 \
    PORT=8080 \
    PYTHONUNBUFFERED=1

EXPOSE 8080
# MCP_PATH (the secret URL path) is set as a host secret, never in this file.
CMD ["python", "server.py"]
