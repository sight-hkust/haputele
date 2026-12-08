# Phase 0 spike (#212): Caddy with the rate-limit module, which the stock
# image lacks (plan §3.7). Production would build this in CI with the same
# pins: the Caddy release and the module version.
FROM caddy:2.10.2-builder-alpine AS builder
RUN xcaddy build v2.10.2 --with github.com/mholt/caddy-ratelimit@v0.1.0

FROM caddy:2.10.2-alpine
COPY --from=builder /usr/bin/caddy /usr/bin/caddy
