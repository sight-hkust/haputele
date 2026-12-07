# Phase 0 spike (#212): Caddy with the rate-limit module, which the stock
# image lacks (plan §3.7). Production would build and pin this in CI.
FROM caddy:2.10-builder-alpine AS builder
RUN xcaddy build --with github.com/mholt/caddy-ratelimit

FROM caddy:2.10-alpine
COPY --from=builder /usr/bin/caddy /usr/bin/caddy
