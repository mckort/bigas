# Stage 1: Build frontend
FROM node:24-slim AS frontend-build
WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json* ./
RUN npm ci
COPY frontend/ ./
ARG VITE_FIREBASE_API_KEY
ARG VITE_FIREBASE_AUTH_DOMAIN
ARG VITE_FIREBASE_PROJECT_ID
ENV VITE_FIREBASE_API_KEY=$VITE_FIREBASE_API_KEY
ENV VITE_FIREBASE_AUTH_DOMAIN=$VITE_FIREBASE_AUTH_DOMAIN
ENV VITE_FIREBASE_PROJECT_ID=$VITE_FIREBASE_PROJECT_ID
RUN npm run build

# Stage 2: Python application
FROM --platform=linux/amd64 python:3.12-slim

RUN groupadd -r bigas && useradd -r -g bigas -d /app -s /usr/sbin/nologin bigas

WORKDIR /app
RUN chown bigas:bigas /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=bigas:bigas app.py openapi.json ./
COPY --chown=bigas:bigas bigas/ ./bigas/
COPY --chown=bigas:bigas plugins/ ./plugins/
COPY --chown=bigas:bigas data/social_post_catalogs/ ./data/social_post_catalogs/
COPY --from=frontend-build --chown=bigas:bigas /frontend/dist ./frontend/dist

USER bigas

EXPOSE 8080

ENV FLASK_APP=app.py
ENV FLASK_RUN_HOST=0.0.0.0
ENV PORT=8080
ENV CHAT_ENABLED=true

CMD ["gunicorn", "--timeout", "900", "--workers", "1", "--threads", "8", "--worker-class", "gthread", "--bind", "0.0.0.0:8080", "app:create_app()"]