"""Production Ory config stays in step with dev (#237, plan §8.1–§8.3).

Ansible renders Kratos's and Hydra's production config from
deployment/ansible/templates/{kratos,hydra}.yml.j2, and dev mounts
ory/{kratos,hydra}/*.yml. They must differ only in what differs by
environment: URLs, listeners, secrets, CORS, Mailpit and log format. The
flows, methods and hooks are compared whole, with every URL and secret
replaced by a placeholder, so a hook added to one and not the other fails
here. So do the production compose file's admin network (§2.7) and the
secrets and settings the templates use.

Reads files outside backend/, so it skips where only backend/ is present
(the image).
"""
import re
from pathlib import Path

import jinja2
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deployment"
TEMPLATES = DEPLOY / "ansible" / "templates"

pytestmark = pytest.mark.skipif(
    not (TEMPLATES / "kratos.yml.j2").exists() or not (ROOT / "ory").exists(),
    reason="needs the repo's ory/ and deployment/ directories",
)

APP = "https://haputele.example"
SECRETS = {
    "KRATOS_WEBHOOK_SECRET": "sample-webhook-secret",
    "KRATOS_SECRETS_COOKIE": "sample-cookie-secret",
    "KRATOS_SECRETS_CIPHER": "x" * 32,
    "KRATOS_SECRETS_DEFAULT": "sample-default-secret",
    "HYDRA_SECRETS_SYSTEM": "sample-system-secret",
    "OIDC_CLIENT_SECRET": "sample-client-secret",
    "KRATOS_DB_PASSWORD": "samplekratospw",
    "HYDRA_DB_PASSWORD": "samplehydrapw",
}

# Longest first: each string that starts with one of these has it replaced.
DEV_URLS = [
    ("http://localhost:4433", "{KRATOS_PUBLIC}"),
    ("http://localhost:4444", "{HYDRA_PUBLIC}"),
    ("http://localhost:3000", "{APP}"),
    ("http://api:8001", "{API_INTERNAL}"),
    ("http://kratos:4434", "{KRATOS_ADMIN}"),
    ("http://hydra:4445", "{HYDRA_ADMIN}"),
    ("dev-only-kratos-webhook-secret-change-me", "{WEBHOOK_SECRET}"),
]
PROD_URLS = [
    (f"{APP}/.ory/kratos/public", "{KRATOS_PUBLIC}"),
    (f"{APP}/.ory/hydra", "{HYDRA_PUBLIC}"),
    (APP, "{APP}"),
    ("http://api-internal:8001", "{API_INTERNAL}"),
    ("http://kratos-admin:4434", "{KRATOS_ADMIN}"),
    ("http://hydra-admin:4445", "{HYDRA_ADMIN}"),
    (SECRETS["KRATOS_WEBHOOK_SECRET"], "{WEBHOOK_SECRET}"),
]


def _normalize(value, subs):
    if isinstance(value, dict):
        return {k: _normalize(v, subs) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize(v, subs) for v in value]
    if isinstance(value, str):
        for old, new in subs:
            if value.startswith(old):
                return new + value[len(old):]
    return value


def _render(name: str, **extra) -> str:
    env = jinja2.Environment(undefined=jinja2.StrictUndefined, keep_trailing_newline=True)
    template = env.from_string((TEMPLATES / name).read_text())
    return template.render(
        FRONTEND_BASE_URL=APP, KRATOS_SESSION_LIFESPAN_MIN="480", secrets=SECRETS, **extra
    )


def _minutes(duration: str) -> int:
    match = re.fullmatch(r"(\d+)([hm])", duration)
    assert match, duration
    number, unit = match.groups()
    return int(number) * (60 if unit == "h" else 1)


@pytest.fixture(scope="module")
def kratos():
    dev = yaml.safe_load((ROOT / "ory/kratos/kratos.yml").read_text())
    prod = yaml.safe_load(_render("kratos.yml.j2"))
    return _normalize(dev, DEV_URLS), _normalize(prod, PROD_URLS)


@pytest.fixture(scope="module")
def hydra():
    dev = yaml.safe_load((ROOT / "ory/hydra/hydra.yml").read_text())
    prod = yaml.safe_load(_render("hydra.yml.j2"))
    return _normalize(dev, DEV_URLS), _normalize(prod, PROD_URLS)


@pytest.fixture(scope="module")
def compose():
    dev = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    prod = yaml.safe_load((DEPLOY / "ansible/files/docker-compose.prod.yml").read_text())
    return dev, prod


def test_kratos_flows_methods_and_hooks_match_dev(kratos):
    dev, prod = kratos
    dev_self = {k: v for k, v in dev["selfservice"].items() if k != "allowed_return_urls"}
    prod_self = {k: v for k, v in prod["selfservice"].items() if k != "allowed_return_urls"}
    assert prod_self == dev_self
    # The whole origin, which covers Hydra's sub-path for override_return_to.
    assert prod["selfservice"]["allowed_return_urls"] == ["{APP}"]
    for key in ("oauth2_provider", "identity", "hashers", "ciphers"):
        assert prod[key] == dev[key], key


def test_kratos_courier_posts_to_the_api_with_no_smtp(kratos):
    dev, prod = kratos
    assert prod["courier"] == {k: v for k, v in dev["courier"].items() if k != "smtp"}
    assert prod["courier"]["http"]["request_config"]["url"] == (
        "{API_INTERNAL}/internal/kratos/courier"
    )


def test_kratos_production_differences(kratos):
    dev, prod = kratos
    assert _minutes(prod["session"]["lifespan"]) == _minutes(dev["session"]["lifespan"])
    assert prod["serve"]["public"] == {"base_url": "{KRATOS_PUBLIC}/"}, "no CORS in production"
    assert prod["serve"]["admin"]["base_url"] == "{KRATOS_ADMIN}/"
    assert prod["log"] == {"level": "info", "format": "json", "leak_sensitive_values": False}
    assert set(prod["secrets"]) == set(dev["secrets"])
    assert all(len(v) == 1 for v in prod["secrets"].values())


def test_hydra_matches_dev(hydra):
    dev, prod = hydra
    for key in ("oauth2", "oidc"):
        assert prod[key] == dev[key], key
    assert prod["serve"]["cookies"] == dev["serve"]["cookies"]
    assert {k: v for k, v in prod["urls"].items() if k != "self"} == {
        k: v for k, v in dev["urls"].items() if k != "self"
    }
    assert prod["urls"]["self"] == {"issuer": "{HYDRA_PUBLIC}/", "public": "{HYDRA_PUBLIC}/"}
    assert prod["log"] == {"level": "info", "format": "json", "leak_sensitive_values": False}
    assert set(prod["secrets"]) == set(dev["secrets"]) == {"system"}


def test_ory_images_match_dev(compose):
    dev, prod = compose
    for name in ("kratos", "kratos-migrate", "hydra", "hydra-migrate"):
        assert prod["services"][name]["image"] == dev["services"][name]["image"], name


def test_admin_listeners_only_on_the_internal_network(compose):
    _, prod = compose
    services, network = prod["services"], prod["networks"]["ory_admin"]
    assert network["internal"] is True

    def admin_address(name):
        return services[name]["networks"]["ory_admin"]["ipv4_address"]

    assert yaml.safe_load(_render("kratos.yml.j2"))["serve"]["admin"]["host"] == admin_address(
        "kratos"
    )
    assert yaml.safe_load(_render("hydra.yml.j2"))["serve"]["admin"]["host"] == admin_address(
        "hydra"
    )
    assert services["api"]["environment"]["INTERNAL_HOST"] == admin_address("api")
    assert services["kratos"]["networks"]["ory_admin"]["aliases"] == ["kratos-admin"]
    assert services["hydra"]["networks"]["ory_admin"]["aliases"] == ["hydra-admin"]
    assert services["api"]["networks"]["ory_admin"]["aliases"] == ["api-internal"]

    # Fixed addresses sit below the range Docker hands out automatically.
    (ipam,) = network["ipam"]["config"]
    assert ipam == {"subnet": "10.251.1.0/24", "ip_range": "10.251.1.128/25"}
    for name in ("kratos", "hydra", "api"):
        assert admin_address(name).startswith("10.251.1.")
        assert int(admin_address(name).rsplit(".", 1)[1]) < 128

    def networks_of(service):
        nets = service.get("networks", ["default"])
        return set(nets) if isinstance(nets, (list, dict)) else set()

    on_admin = {name for name, s in services.items() if "ory_admin" in networks_of(s)}
    assert on_admin == {"api", "kratos", "hydra", "hydra-client", "identity-reconcile"}
    for name in ("caddy", "frontend", "livekit"):
        assert "ory_admin" not in networks_of(services[name]), name


def test_ory_runs_without_dev_mode_and_migrates_only_from_the_playbook(compose):
    _, prod = compose
    services = prod["services"]
    for name in ("kratos", "hydra"):
        assert "--dev" not in services[name]["command"], name
        assert "profiles" not in services[name], name
        # `up` recreates it when its config files change (env.j2).
        assert services[name]["labels"] == {
            "haputele.config-checksum": f"${{{name.upper()}_CONFIG_CHECKSUM}}"
        }, name
    for name, port in (("kratos", "4433"), ("hydra", "4444")):
        assert f"127.0.0.1:{port}/health/ready" in " ".join(services[name]["healthcheck"]["test"])
    for name in ("db-init", "kratos-migrate", "hydra-migrate", "hydra-client"):
        assert services[name]["profiles"] == ["setup"], name
    for name in ("kratos", "hydra"):
        assert services[name]["environment"]["SQA_OPT_OUT"] == "true", name
    assert "mailpit" not in services
    assert "kratos" not in services["api"].get("depends_on", {})
    assert "hydra" not in services["api"].get("depends_on", {})


def test_env_agrees_with_the_ory_configs(kratos, hydra):
    class Blank(jinja2.Undefined):
        """env.j2 has many settings this test doesn't need."""

        def __getattr__(self, _name):
            return Blank()

    env = jinja2.Environment(undefined=Blank, keep_trailing_newline=True)
    text = env.from_string((TEMPLATES / "env.j2").read_text()).render(
        FRONTEND_BASE_URL=APP, KRATOS_SESSION_LIFESPAN_MIN="480", secrets=SECRETS
    )
    values = dict(
        line.split("=", 1) for line in text.splitlines() if line and not line.startswith("#")
    )
    _, kratos_prod = kratos
    _, hydra_prod = hydra
    assert _normalize(values["OIDC_ISSUER"], PROD_URLS) == hydra_prod["urls"]["self"]["issuer"]
    assert values["OIDC_REDIRECT_URI"] == f"{APP}/api/auth/callback"
    assert values["OIDC_POST_LOGOUT_REDIRECT_URI"] == f"{APP}/login"
    assert values["KRATOS_WEBHOOK_SECRET"] == SECRETS["KRATOS_WEBHOOK_SECRET"]
    assert int(values["KRATOS_SESSION_LIFESPAN_MIN"]) == _minutes(
        kratos_prod["session"]["lifespan"]
    )
    assert values["KRATOS_DSN"] == (
        f"postgres://kratos:{SECRETS['KRATOS_DB_PASSWORD']}@db:5432/kratos?sslmode=disable"
    )
    assert values["HYDRA_DSN"] == (
        f"postgres://hydra:{SECRETS['HYDRA_DB_PASSWORD']}@db:5432/hydra?sslmode=disable"
    )


def test_every_secret_the_templates_use_is_in_the_vault():
    used = set()
    for template in TEMPLATES.glob("*.j2"):
        used |= set(re.findall(r"secrets\.([A-Z][A-Z0-9_]*)", template.read_text()))
    locals_tf = (DEPLOY / "locals.tf").read_text()
    vault = locals_tf[locals_tf.index("vault_secrets = {") :]
    vault = vault[: vault.index("\n  }")]
    defined = set(re.findall(r"^\s+([A-Z][A-Z0-9_]*)\s+=", vault, re.MULTILINE))
    assert used <= defined, sorted(used - defined)


def test_the_app_connects_as_its_own_role(compose):
    """Not the superuser, which can read every database, Kratos's included
    (#238, plan §8.2). init-databases.sh creates the role from db-init's
    environment and gives it the app database."""
    locals_tf = (DEPLOY / "locals.tf").read_text()
    (url,) = re.findall(r'^\s+database_url\s+=\s+(.+)$', locals_tf, re.MULTILINE)
    assert "${var.app_db_user}:${random_password.app_db.result}@" in url
    assert "postgres_user" not in url and "postgres_password" not in url

    _, prod = compose
    env = prod["services"]["db-init"]["environment"]
    assert env["APP_DB_USER"] == "${APP_DB_USER}"
    assert env["APP_DB_PASSWORD"] == "${APP_DB_PASSWORD}"
    script = (DEPLOY / "ansible/files/init-databases.sh").read_text()
    assert ':"app_user" LOGIN NOSUPERUSER' in script


def test_every_production_container_logs_to_the_journal(compose):
    """Kratos's login failures and Caddy's 429s live only in the logs, which
    the host's journal keeps for about 90 days (plan §8.7, #240)."""
    _, prod = compose
    for name, service in prod["services"].items():
        assert service.get("logging") == {
            "driver": "journald",
            "options": {"tag": "{{.Name}}"},
        }, name
    reconcile = prod["services"]["identity-reconcile"]["environment"]
    assert reconcile["AUTH_EVENTS_RETENTION_DAYS"] == "${AUTH_EVENTS_RETENTION_DAYS:-365}"


def _caddy_directives(text: str) -> str:
    """The Caddyfile without its comments."""
    return "\n".join(line.split("#", 1)[0] for line in text.splitlines())


def _matcher_paths(text: str, name: str) -> set[str]:
    block = text[text.index(f"@{name} {{") : text.index("}", text.index(f"@{name} {{"))]
    return {p for line in block.splitlines() if line.strip().startswith("path ") for p in line.split()[1:]}


def _zones(text: str) -> dict[str, tuple[str, str]]:
    """zone name -> (path it limits, key)."""
    zones = {}
    for name, body in re.findall(r"zone (\w+) \{(.*?)\n\t\t\}", text, re.DOTALL):
        path = re.search(r"path (\S+)", body).group(1)
        key = re.search(r"key (\S+)", body).group(1)
        zones[name] = (path, key)
    return zones


def test_caddy_serves_ory_exactly_as_phase_0_verified():
    """Production's Caddyfile (#239) proxies the same paths, with the same
    cross-site check and rate-limit zones, as the spike that probe.py and
    smoke.py verified (ory/spikes/subpath/Caddyfile, plan §8.5)."""
    import yaml as _yaml

    group_vars = _yaml.safe_load((DEPLOY / "ansible/group_vars/all.yml").read_text())
    env = jinja2.Environment(undefined=jinja2.StrictUndefined, keep_trailing_newline=True)
    prod = _caddy_directives(
        env.from_string((TEMPLATES / "Caddyfile.j2").read_text()).render(
            domain="haputele.example", FRONTEND_BASE_URL=APP,
            caddy_rate_limits=group_vars["caddy_rate_limits"],
        )
    )
    spike = _caddy_directives((ROOT / "ory/spikes/subpath/Caddyfile").read_text())

    for name in ("kratos", "hydra"):
        assert _matcher_paths(prod, name) == _matcher_paths(spike, name), name
    # Writes only from this origin's own pages (plan §2.5).
    checks = re.findall(r"expression `(.*)`", prod)
    assert checks == [c.replace("http://localhost:8080", APP) for c in re.findall(r"expression `(.*)`", spike)]
    assert len(checks) == 2
    assert _zones(prod) == _zones(spike)
    for zone, events in (
        ("kratos_login", "login"), ("kratos_recovery_ip", "recovery"),
        ("kratos_recovery_all", "recovery_all"), ("kratos_settings", "settings"),
    ):
        block = prod[prod.index(f"zone {zone} {{") :]
        assert re.search(r"events (\d+)", block).group(1) == str(group_vars["caddy_rate_limits"][events])
    assert "order rate_limit before handle" in prod
    assert "handle /.ory/* {\n\t\trespond 404" in prod
    assert "wrap json" in prod
    # The api's internal listener (Kratos's webhook and courier) stays
    # unreachable from outside.
    assert "8001" not in prod


def test_caddy_is_recreated_when_its_config_changes(compose):
    _, prod = compose
    assert prod["services"]["caddy"]["labels"] == {
        "haputele.config-checksum": "${CADDY_CONFIG_CHECKSUM}"
    }
