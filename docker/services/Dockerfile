
FROM node:22-alpine

WORKDIR /app

COPY backend/services/package.json backend/services/package-lock.json* ./
RUN npm install --omit=dev --no-audit --no-fund

COPY backend/services/ ./

ENV SERVICE_NAME=unknown-service \
    NEXUS_INGEST_URL=http://nexus-api:8000 \
    REDIS_URI=redis://redis:6379

EXPOSE 3001 3002 3003

CMD ["node", "order.js"]
