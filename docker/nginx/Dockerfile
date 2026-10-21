# NGINX — the edge layer.
#
# The official image is used unmodified: the tracing module that would let
# NGINX originate spans is not available in it, so NGINX does not create
# spans. It forwards the client's `traceparent` to the upstream and records
# it in its access log, which is enough for the edge to join a trace
# without contributing an extra hop.
#
# That is a deliberate trade, and it is stated rather than hidden: NGINX
# access logs alone cannot establish a request path. The application hops
# carry the spans; NGINX carries the evidence that it was there.

FROM nginx:1.27-alpine

COPY docker/nginx/nginx.conf /etc/nginx/nginx.conf

EXPOSE 80

HEALTHCHECK --interval=5s --timeout=2s --retries=10 \
    CMD wget -qO- http://127.0.0.1/health || exit 1
