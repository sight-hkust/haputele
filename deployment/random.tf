# Auto-generated secrets for things this stack owns end-to-end. Each is used
# only when the corresponding var is left empty (see locals in nomad.tf), so an
# operator can still pin a value explicitly. special=false everywhere: these
# values get interpolated into a DSN, a YAML doc, and rendered Nomad jobspecs,
# where punctuation would otherwise need escaping.
#
# NOT generated here: Resend and Cloudflare R2 credentials — those are issued by
# third parties and come from sops (data.sops_file.secrets).

resource "random_password" "postgres" {
  length  = 32
  special = false
}

# The app's own database role (#238). Alphanumeric, so DATABASE_URL needs no
# escaping. init-databases.sh sets it on every deploy, so the database
# follows a rotation; but like any secret here, rotating it replaces the VM
# until secrets reach the VM through Ansible alone (#234).
resource "random_password" "app_db" {
  length  = 32
  special = false

  lifecycle {
    # init-databases.sh would otherwise demote the superuser, or hand the
    # app's database to Kratos or Hydra.
    precondition {
      condition     = var.app_db_user != var.postgres_user
      error_message = "app_db_user must differ from postgres_user: the app's role isn't a superuser."
    }
  }
}

resource "random_password" "jwt_secret" {
  length  = 48
  special = false
}

# LiveKit identifies the keypair by the api key (non-secret) and authenticates
# with the secret. The key is an identifier, so a plain random_string is fine.
resource "random_string" "livekit_api_key" {
  length  = 16
  special = false
}

resource "random_password" "livekit_api_secret" {
  length  = 40
  special = false
}

# Ory Kratos and Hydra (#237, plan §8.3). Kratos's cookie, cipher and default
# secrets and Hydra's system secret sign and encrypt what those services
# store: a database dump is only usable with the secrets it was made under
# (plan §8.4), so rotate them only Ory's way, keeping the old value as a
# fallback, never by replacing these resources. They ignore changes to
# their arguments, so editing one can't replace it by accident; only an
# explicit -replace or taint does. (Not prevent_destroy, which would also
# block the Deployment workflow's destroy.)
resource "random_password" "kratos_secrets_cookie" {
  length  = 48
  special = false

  # Changing length or special would replace it (see above).
  lifecycle {
    ignore_changes = all
  }
}

# xchacha20-poly1305 takes exactly 32 characters.
resource "random_password" "kratos_secrets_cipher" {
  length  = 32
  special = false

  # Changing length or special would replace it (see above).
  lifecycle {
    ignore_changes = all
  }
}

resource "random_password" "kratos_secrets_default" {
  length  = 48
  special = false

  # Changing length or special would replace it (see above).
  lifecycle {
    ignore_changes = all
  }
}

resource "random_password" "hydra_secrets_system" {
  length  = 48
  special = false

  # Changing length or special would replace it (see above).
  lifecycle {
    ignore_changes = all
  }
}

# The app's OAuth2 client secret, shared by the api and the hydra-client job.
resource "random_password" "oidc_client_secret" {
  length  = 48
  special = false
}

# Kratos's webhook and courier send it to the api's internal listener.
resource "random_password" "kratos_webhook_secret" {
  length  = 48
  special = false
}

# Login roles that own the kratos and hydra databases (init-databases.sh).
resource "random_password" "kratos_db" {
  length  = 32
  special = false
}

resource "random_password" "hydra_db" {
  length  = 32
  special = false
}
