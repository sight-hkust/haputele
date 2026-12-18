# The Caddy that production runs (#235): stock Caddy plus the rate-limit
# module, which the stock image lacks. Self-hosted Kratos has no rate
# limiting of its own, so Caddy limits the login, recovery and settings
# POSTs (plan §3.7). Phase 0 (#212) verified the module and the limits; see
# ory/spikes/caddy/ and ory/spikes/subpath/Caddyfile.
#
# Pinned: the Caddy release by the two image tags (Dependabot bumps them
# together), the module by its tag. CI builds and pushes this as
# ghcr.io/sight-hkust/haputele-caddy (.github/workflows/docker.yml), and
# production runs a built tag (docker_image_caddy in terraform.tfvars).

FROM caddy:2.11.9-builder-alpine AS builder
# With no version argument, xcaddy builds the builder image's own release
# ($CADDY_VERSION), so the binary always matches the tags above.
RUN xcaddy build --with github.com/mholt/caddy-ratelimit@v0.1.0

FROM caddy:2.11.9-alpine
COPY --from=builder /usr/bin/caddy /usr/bin/caddy
# Fail the build, not production, if the module didn't make it in.
RUN caddy list-modules | grep -qx 'http.handlers.rate_limit'
