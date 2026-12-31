# Build context is the REPO ROOT (Railway: no Root Directory; Dockerfile path relay/Dockerfile), so the relay can later share screen.py with the scan.
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1
WORKDIR /app
COPY relay/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY screen.py relay/signer.py relay/rowmath.py relay/rowlist.py relay/stops.py relay/relay.py ./
CMD ["python", "relay.py"]
