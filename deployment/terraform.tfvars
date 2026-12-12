# Pinned production image versions — the source of truth for what runs in prod.
#
#   Release:  bump the tag here, open a PR, merge, then run the Deployment
#             workflow (intent=apply). The running version is recorded in git.
#   Rollback: `git revert` this change (or use the deploy workflow's `image_tag`
#             input for an immediate, commit-free rollback).
#
# Terraform auto-loads terraform.tfvars, overriding the variable defaults. Always
# pin an IMMUTABLE tag here — a YYMM.MINOR.PATCH release (:2608.0.0) or a commit (:sha-abc1234).
# Never :latest: it defeats reproducibility, and `terraform plan` can't show a diff
# when its contents change out from under you.
#
# NOTE: the referenced tag must already exist in GHCR before you apply, or the
# Ansible `docker compose pull` step fails. For a new release, push the git tag and
# wait for the "Build Docker images" workflow to go green first.
docker_image_backend  = "ghcr.io/sight-hkust/haputele-backend:2611.0.0"
docker_image_frontend = "ghcr.io/sight-hkust/haputele-frontend:2611.0.0"

# Caddy (deployment/caddy/, #235) is pinned on its own: CI builds it only when
# deployment/caddy/ changes and on release tags, so its tags don't follow every
# app commit, and the image_tag override in deploy.yml leaves it alone. Pin the
# :sha-<commit> of the build that landed a change there. Before the first pin:
# the VM pulls without logging in, and GHCR creates a new package private, so
# make ghcr.io/sight-hkust/haputele-caddy public (package settings) and check
# the tag is listed. Unset, it runs stock caddy:2-alpine (variables.tf), which
# lacks the rate-limit module.
