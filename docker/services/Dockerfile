# A NEXUS workload fixture.
#
# One image serves all three application services. The compose file selects
# the service with SERVICE_NAME and the command, so the three share a
# build layer and stay in lockstep.
#
# The fixtures are not product code. Their job is to produce a realistic,
# traceable failure environment.

FROM node:22-alpine

WORKDIR /app

# Install dependencies first so the layer is cached across code changes.
COPY backend/services/package.json backend/services/package-lock.json* ./
RUN npm install --omit=dev --no-audit --no-fund

COPY backend/services/ ./

ENV SERVICE_NAME=unknown-service \
    NEXUS_INGEST_URL=http://nexus-api:8000 \
    REDIS_URI=redis://redis:6379

EXPOSE 3001 3002 3003

CMD ["node", "order.js"]
