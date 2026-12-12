# Secret/config selection moved here when nomad.tf was removed. Each generated
# secret is used only when the matching var is left empty, so an operator can
# still pin a value explicitly.
locals {
  postgres_password  = var.postgres_password != "" ? var.postgres_password : random_password.postgres.result
  jwt_secret         = var.jwt_secret != "" ? var.jwt_secret : random_password.jwt_secret.result
  livekit_api_key    = var.livekit_api_key != "" ? var.livekit_api_key : random_string.livekit_api_key.result
  livekit_api_secret = var.livekit_api_secret != "" ? var.livekit_api_secret : random_password.livekit_api_secret.result

  # The api reaches postgres over the docker compose network by service name
  # ("db"), not 127.0.0.1 as the old host-networked Nomad jobs did. It
  # connects as its own role, not the superuser, so it can't read the kratos
  # and hydra databases (#238, plan §8.2); init-databases.sh creates it.
  database_url = var.database_url != "" ? var.database_url : "postgresql+psycopg2://${var.app_db_user}:${random_password.app_db.result}@db:5432/${var.postgres_db}"

  # Public-facing URLs default to the served domain. /livekit matches the Caddy
  # route that strips the prefix before proxying to the LiveKit signaling port.
  frontend_base_url = var.frontend_base_url != "" ? var.frontend_base_url : "https://${var.domain}"
  livekit_url       = var.livekit_url != "" ? var.livekit_url : "wss://${var.domain}/livekit"

  # Each institution's OIDC client secret (plan §9.2, #264), by its Kratos
  # provider id: secrets.yaml's kratos_oidc.<id>.client_secret, for the
  # providers in group_vars' kratos_oidc_providers. The sops provider
  # flattens nested keys with dots, which is why an id has none
  # (kratos.yml.j2 checks). Empty until an institution is onboarded
  # (docs/runbooks/ory-sso-onboarding.md).
  kratos_oidc_client_secrets = {
    for key, value in data.sops_file.secrets.data :
    trimsuffix(trimprefix(key, "kratos_oidc."), ".client_secret") => value
    if startswith(key, "kratos_oidc.") && endswith(key, ".client_secret")
  }

  # Secrets only. Flat ENVVAR -> value map (KRATOS_OIDC_CLIENT_SECRETS alone
  # is a map by provider id); yamlencoded, ansible-vault-encrypted
  # (see vault.tf), and shipped to the VM via cloud-init. The Ansible playbook
  # decrypts it and merges it into /opt/haputele/.env. DATABASE_URL lives here
  # because it embeds the postgres password.
  vault_secrets = {
    POSTGRES_PASSWORD     = local.postgres_password
    DATABASE_URL          = local.database_url
    JWT_SECRET            = local.jwt_secret
    LIVEKIT_API_KEY       = local.livekit_api_key
    LIVEKIT_API_SECRET    = local.livekit_api_secret
    S3_ENDPOINT_URL       = data.sops_file.secrets.data["cloudflare_r2.endpoint"]
    S3_BUCKET             = data.sops_file.secrets.data["cloudflare_r2.bucket_name"]
    S3_ACCESS_KEY_ID      = data.sops_file.secrets.data["cloudflare_r2.access_key_id"]
    S3_SECRET_ACCESS_KEY  = data.sops_file.secrets.data["cloudflare_r2.secret_access_key"]
    RESEND_API_KEY        = data.sops_file.secrets.data["resend.api_key"]
    RESEND_WEBHOOK_SECRET = var.resend_webhook_secret

    # Ory Kratos and Hydra (#237, random.tf).
    KRATOS_SECRETS_COOKIE  = random_password.kratos_secrets_cookie.result
    KRATOS_SECRETS_CIPHER  = random_password.kratos_secrets_cipher.result
    KRATOS_SECRETS_DEFAULT = random_password.kratos_secrets_default.result
    HYDRA_SECRETS_SYSTEM   = random_password.hydra_secrets_system.result
    OIDC_CLIENT_SECRET     = random_password.oidc_client_secret.result
    KRATOS_WEBHOOK_SECRET  = random_password.kratos_webhook_secret.result
    KRATOS_DB_PASSWORD     = random_password.kratos_db.result
    HYDRA_DB_PASSWORD      = random_password.hydra_db.result

    # Institutional SSO (#264): { <provider id> = <client secret> }, read by
    # kratos.yml.j2 only for the providers in kratos_oidc_providers.
    KRATOS_OIDC_CLIENT_SECRETS = local.kratos_oidc_client_secrets

    # The app's database role (#238): DATABASE_URL embeds it too.
    APP_DB_PASSWORD = random_password.app_db.result
  }

  # Non-secret config. Exposed as the ansible_extra_vars output, passed to the
  # playbook with `-e @vars.json`. Numbers/bools are stringified so they survive
  # the env-file round-trip and JSON typing cleanly.
  ansible_extra_vars = {
    domain                = var.domain
    docker_image_backend  = var.docker_image_backend
    docker_image_frontend = var.docker_image_frontend
    docker_image_caddy    = var.docker_image_caddy

    LIVEKIT_URL              = local.livekit_url
    FRONTEND_BASE_URL        = local.frontend_base_url
    POSTGRES_DB              = var.postgres_db
    POSTGRES_USER            = var.postgres_user
    APP_DB_USER              = var.app_db_user
    JWT_ALG                  = var.jwt_alg
    JWT_EXPIRE_MIN           = tostring(var.jwt_expire_min)
    COOKIE_SECURE            = tostring(var.cookie_secure)
    COOKIE_SAMESITE          = var.cookie_samesite
    COOKIE_DOMAIN            = var.cookie_domain
    CORS_ALLOW_ORIGINS       = var.cors_allow_origins
    MASTER_CONSENT_VERSION   = var.master_consent_version
    APP_TIMEZONE             = var.app_timezone
    S3_REGION                = var.s3_region
    S3_FORCE_PATH_STYLE      = tostring(var.s3_force_path_style)
    RESEND_FROM              = var.resend_from
    RESEND_REPLY_TO          = var.resend_reply_to
    DOCTOR_INVITE_TTL_HOURS  = tostring(var.doctor_invite_ttl_hours)
    NEXT_PUBLIC_API_URL      = var.next_public_api_url
    NEXT_PUBLIC_APP_TIMEZONE = var.next_public_app_timezone
  }
}
