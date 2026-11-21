
FROM nginx:1.27-alpine

COPY docker/nginx/nginx.conf /etc/nginx/nginx.conf

EXPOSE 80

HEALTHCHECK --interval=5s --timeout=2s --retries=10 \
    CMD wget -qO- http://127.0.0.1/health || exit 1
