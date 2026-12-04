FROM node:20-bookworm-slim AS frontend-builder

WORKDIR /frontend
COPY frontend/package.json ./
RUN npm install --no-audit --no-fund

ARG NEXT_PUBLIC_API_URL=SAME_ORIGIN
ARG NEXT_PUBLIC_GOOGLE_CLIENT_ID=
ENV NEXT_PUBLIC_API_URL=${NEXT_PUBLIC_API_URL}
ENV NEXT_PUBLIC_GOOGLE_CLIENT_ID=${NEXT_PUBLIC_GOOGLE_CLIENT_ID}

COPY frontend/ .
RUN mkdir -p public && npm run build

FROM python:3.11-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    libpq-dev \
    nginx \
    curl \
    zstd \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

RUN curl -fsSL https://ollama.com/install.sh | sh

COPY --from=frontend-builder /usr/local/bin/node /usr/local/bin/node

COPY backend/requirements.txt /app/backend/requirements.txt
RUN pip install --no-cache-dir -r /app/backend/requirements.txt

COPY backend /app/backend
COPY AI/Modelfile /app/AI/Modelfile
COPY --from=frontend-builder /frontend/public /app/frontend/public
COPY --from=frontend-builder /frontend/.next/standalone /app/frontend
COPY --from=frontend-builder /frontend/.next/static /app/frontend/.next/static
COPY nginx/nginx.hf.conf /etc/nginx/nginx.conf
COPY start.hf.sh /app/start.hf.sh

RUN sed -i 's/\r$//' /app/start.hf.sh && chmod +x /app/start.hf.sh

ENV NODE_ENV=production
ENV STORAGE_PATH=/tmp/storage/uploads

EXPOSE 7860
CMD ["/app/start.hf.sh"]
