"""Production Ory config stays in step with dev (#237, plan §8.1–§8.3).

Ansible renders Kratos's and Hydra's production config from
deployment/ansible/templates/{kratos,hydra}.yml.j2, and dev mounts
ory/{kratos,hydra}/*.yml. They must differ only in what differs by
environment: URLs, listeners, secrets, CORS, Mailpit, log format and the
institutions' SSO providers (#264), which the template checks too. The
flows, methods and hooks are compared whole, with every URL and secret
replaced by a placeholder, so a hook added to one and not the other fails
here. So do the production compose file's admin network (§2.7) and the
secrets and settings the templates use.

Reads files outside backend/, so it skips where only backend/ is present
(the image).
"""
import ast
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
    "KRATOS_OIDC_CLIENT_SECRETS": {
        "clinic-a": "sample-clinic-a-secret",
        "hku-entra": "sample-entra-secret",
    },
}

# Institutional SSO (#264): group_vars' kratos_oidc_providers, one of each kind.
GENERIC = {
    "id": "clinic-a",
    "label": "Clinic A",
    "provider": "generic",
    "issuer_url": "https://idp.clinic-a.example/realms/staff",
    "client_id": "haputele",
    "scope": ["openid", "email"],
}
MICROSOFT = {
    "id": "hku-entra",
    "label": 'HKU "Med"',
    "provider": "microsoft",
    "microsoft_tenant": "8eaef023-2b34-4da1-9baa-8bc8c9d6a490",
    "client_id": "11111111-2222-3333-4444-555555555555",
    "scope": ["openid", "profile", "email"],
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
    # As Ansible's template task renders: trim_blocks, and its `match` test.
    env = jinja2.Environment(
        undefined=jinja2.StrictUndefined, keep_trailing_newline=True, trim_blocks=True
    )
    env.tests["match"] = lambda value, pattern: re.match(pattern, value) is not None
    template = env.from_string((TEMPLATES / name).read_text())
    extra.setdefault("secrets", SECRETS)
    extra.setdefault("kratos_oidc_providers", [])
    return template.render(FRONTEND_BASE_URL=APP, KRATOS_SESSION_LIFESPAN_MIN="480", **extra)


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


def _without_sso(selfservice):
    """selfservice without allowed_return_urls and the OIDC method, whose
    providers differ by environment (the SSO tests below)."""
    rest = {k: v for k, v in selfservice.items() if k != "allowed_return_urls"}
    rest["methods"] = {k: v for k, v in rest["methods"].items() if k != "oidc"}
    return rest


def test_kratos_flows_methods_and_hooks_match_dev(kratos):
    dev, prod = kratos
    assert _without_sso(prod["selfservice"]) == _without_sso(dev["selfservice"])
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


def _render_caddy(group_vars, providers):
    prod = _render(
        "Caddyfile.j2",
        kratos_oidc_providers=providers,
        domain="haputele.example",
        caddy_rate_limits=group_vars["caddy_rate_limits"],
        caddy_log_redact=group_vars["caddy_log_redact"],
    )
    return _caddy_directives(prod)


@pytest.fixture(scope="module")
def caddy():
    """(production's rendered Caddyfile, the Phase 0 spike's, group_vars)."""
    group_vars = yaml.safe_load((DEPLOY / "ansible/group_vars/all.yml").read_text())
    prod = _render_caddy(group_vars, group_vars["kratos_oidc_providers"])
    spike = (ROOT / "ory/spikes/subpath/Caddyfile").read_text()
    return prod, _caddy_directives(spike), group_vars


SAME_ORIGIN = '{header.Sec-Fetch-Site} in ["", "same-origin", "none"] && {header.Origin} in ["", "%s"]' % APP


def _matcher(text: str, name: str) -> tuple[set[str], str]:
    """A named matcher's paths and expression."""
    block = text[text.index(f"@{name} {{") : text.index("\n\t}", text.index(f"@{name} {{"))]
    paths = {p for line in block.splitlines() if line.strip().startswith("path ") for p in line.split()[1:]}
    return paths, re.search(r"expression `(.*)`", block).group(1)


def _zones(text: str) -> dict[str, dict[str, str]]:
    """zone name -> its path, key, events and expression."""
    fields = r"(path|key|events|expression) `?(.*?)`?$"
    return {
        name: {m.group(1): m.group(2) for m in re.finditer(fields, body, re.M)}
        for name, body in re.findall(r"zone (\w+) \{(.*?)\n\t\t\}", text, re.S)
    }


@pytest.mark.parametrize("providers", [None, [], [GENERIC], [GENERIC, MICROSOFT]])
def test_caddy_serves_ory_on_the_allowlist_phase_0_verified(caddy, providers):
    """Production's Caddyfile (#239) proxies the paths, with the cross-site
    check, that probe.py and smoke.py verified on the spike's in Phase 0
    (ory/spikes/subpath/Caddyfile, plan §8.5); writes only from the app's
    own origin (plan §2.5)."""
    prod, spike, group_vars = caddy
    if providers is None:
        providers = group_vars["kratos_oidc_providers"]
    else:
        prod = _render_caddy(group_vars, providers)
    callbacks = {
        f"/.ory/kratos/public/self-service/methods/oidc/callback/{p['id']}" for p in providers
    }
    for name in ("kratos", "hydra"):
        prod_paths, prod_check = _matcher(prod, name)
        spike_paths, spike_check = _matcher(spike, name)
        assert prod_paths == spike_paths | (callbacks if name == "kratos" else set()), name
        assert prod_check == spike_check.replace("http://localhost:8080", APP), name
        assert prod_check == f'{{method}} in ["GET", "HEAD"] || ({SAME_ORIGIN})', name
    assert "handle /.ory/* {\n\t\trespond 404" in prod
    assert "wrap json" in prod
    # The api's internal listener (Kratos's webhook and courier) stays
    # unreachable from outside.
    assert "8001" not in prod


def test_caddy_limits_same_origin_writes_per_client_then_globally(caddy):
    """Only writes the allowlist lets through count (a cross-site POST
    can't use up a clinic's limit), and each client's own limit comes
    first, in its own block, so its refusals take no global slot (plan
    §3.7). In one block caddy-ratelimit checks the most permissive zone
    first."""
    prod, spike, group_vars = caddy
    limits = group_vars["caddy_rate_limits"]
    blocks = re.findall(r"^\trate_limit \{\n(.*?)^\t\}", prod, re.S | re.M)
    assert len(blocks) == 2
    per_client, everyone = map(_zones, blocks)
    path = {name: zone["path"] for name, zone in _zones(spike).items()}

    def zone(name, key, events):
        return {"path": path[name], "key": key, "events": str(events), "expression": SAME_ORIGIN}

    assert per_client == {
        "kratos_login": zone("kratos_login", "{rate_limit_client}", limits["login"]),
        "kratos_recovery_ip": zone("kratos_recovery_ip", "{rate_limit_client}", limits["recovery"]),
        "kratos_settings": zone("kratos_settings", "{rate_limit_client}", limits["settings"]),
    }
    assert everyone == {"kratos_recovery_all": zone("kratos_recovery_all", "recovery", limits["recovery_all"])}
    # A clinic's limit sits under everyone's. (probe.py's check 5 needs
    # more, RECOVERY_EVENTS < RECOVERY_GLOBAL_EVENTS < 2 × RECOVERY_EVENTS,
    # so it runs with its own low limits, not these.)
    assert limits["recovery"] < limits["recovery_all"]


def test_caddy_keys_an_ipv6_client_by_its_64(caddy):
    """One host usually holds a whole IPv6 /64, so the per-client limits
    key on it, not on each address. Caddy gives {remote_host} in RFC 5952
    form, as ipaddress writes it."""
    import ipaddress
    import random

    prod, _, _ = caddy
    block = re.search(r"map \{remote_host\} \{rate_limit_client\} \{\n(.*?)\n\t\}", prod, re.S).group(1)
    rules = [(re.compile(m.group(1)), m.group(2)) for m in re.finditer(r'^\t\t~(\S+) "([^"]+)"$', block, re.M)]
    assert "default {remote_host}" in block and len(rules) == 8

    def key(address: str) -> str:
        hits = [(rule, out) for rule, out in rules if rule.search(address)]
        assert len(hits) <= 1, address
        if not hits:
            return address
        rule, out = hits[0]
        return re.sub(r"\$\{(\d)\}", lambda g: rule.search(address).group(int(g.group(1))), out)

    rng = random.Random(239)
    for _ in range(20000):
        groups = [rng.choice([0, 0, rng.randrange(1, 16), rng.randrange(1, 0x10000)]) for _ in range(8)]
        address = ipaddress.IPv6Address(b"".join(g.to_bytes(2, "big") for g in groups))
        if address.ipv4_mapped:
            continue
        prefix = ":".join(format(g, "x") for g in groups[:4])
        assert key(address.compressed) == f"{prefix}::/64", address.compressed
    assert key("2001:db8:1:2::1") == key("2001:db8:1:2:ffff:ffff:ffff:ffff") == "2001:db8:1:2::/64"
    assert key("2001:db8:1:3::1") != key("2001:db8:1:2::1")
    assert key("203.0.113.9") == "203.0.113.9"


def test_caddy_is_recreated_when_its_config_changes(compose):
    _, prod = compose
    assert prod["services"]["caddy"]["labels"] == {
        "haputele.config-checksum": "${CADDY_CONFIG_CHECKSUM}"
    }


# ── Institutional SSO (plan §9, #264) ──────────────────────────────────

# Kratos v26.2.0's config schema (embedx/config.schema.json), the parts a
# provider entry must meet: selfServiceOIDCProvider's properties (it allows
# no others), what it requires, and its enums. Kratos refuses to start on a
# config that breaks them; checked here so a deploy doesn't find out.
KRATOS_OIDC_PROVIDER_PROPERTIES = {
    "account_linking_mode", "additional_id_token_audiences", "apple_private_key",
    "apple_private_key_id", "apple_team_id", "auth_url", "claims_source", "client_id",
    "client_secret", "fedcm_config_url", "id", "issuer_url", "label", "mapper_url",
    "microsoft_tenant", "net_id_token_origin_header", "organization_id", "pkce", "provider",
    "requested_claims", "scope", "subject_source", "token_url",
}  # fmt: skip
KRATOS_OIDC_REQUIRED = ("id", "provider", "client_id", "mapper_url", "client_secret")


def _schema_problems(oidc) -> list[str]:
    problems = [] if set(oidc) <= {"enabled", "config"} else [f"oidc has {sorted(oidc)}"]
    if not isinstance(oidc.get("enabled"), bool):
        problems.append("oidc.enabled isn't a boolean")
    for provider in oidc.get("config", {}).get("providers", []):
        name = provider.get("id")
        problems += [
            f"{name}: {key} is required"
            for key in KRATOS_OIDC_REQUIRED
            if not isinstance(provider.get(key), str) or not provider[key]
        ]
        unknown = set(provider) - KRATOS_OIDC_PROVIDER_PROPERTIES
        if unknown:
            problems.append(f"{name}: unknown {sorted(unknown)}")
        if ("microsoft_tenant" in provider) != (provider.get("provider") == "microsoft"):
            problems.append(f"{name}: microsoft_tenant is for microsoft, and only microsoft")
        if provider.get("subject_source", "userinfo") not in ("userinfo", "me", "oid"):
            problems.append(f"{name}: subject_source")
        scope = provider.get("scope", [])
        if not isinstance(scope, list) or not all(isinstance(s, str) for s in scope):
            problems.append(f"{name}: scope is a list of strings")
        for key in ("mapper_url", "issuer_url"):
            if key in provider and not re.match(r"[a-z][a-z0-9+.-]*://\S+$", provider[key]):
                problems.append(f"{name}: {key} is a URI")
    return problems


def test_kratos_sso_is_off_without_providers(kratos):
    _, prod = kratos
    assert prod["selfservice"]["methods"]["oidc"] == {"enabled": False}


def test_the_committed_providers_render():
    """group_vars' kratos_oidc_providers, as deployed: CI refuses an entry
    the template would (a multi-tenant Entra issuer, say) before a deploy."""
    group_vars = yaml.safe_load((DEPLOY / "ansible/group_vars/all.yml").read_text())
    providers = group_vars["kratos_oidc_providers"]
    vault = {**SECRETS, "KRATOS_OIDC_CLIENT_SECRETS": {p["id"]: "sample" for p in providers}}
    rendered = _render("kratos.yml.j2", secrets=vault, kratos_oidc_providers=providers)
    oidc = yaml.safe_load(rendered)["selfservice"]["methods"]["oidc"]
    assert oidc["enabled"] is bool(providers)
    assert _schema_problems(oidc) == []


def test_kratos_renders_a_generic_and_a_microsoft_provider(kratos):
    _, without = kratos
    rendered = yaml.safe_load(
        _render("kratos.yml.j2", kratos_oidc_providers=[GENERIC, MICROSOFT])
    )
    oidc = rendered["selfservice"]["methods"]["oidc"]
    assert oidc["enabled"] is True
    assert _schema_problems(oidc) == []
    generic, microsoft = oidc["config"]["providers"]
    mapper = "file:///etc/config/kratos/oidc.jsonnet"
    assert generic == {**GENERIC, "client_secret": "sample-clinic-a-secret", "mapper_url": mapper}
    assert microsoft == {
        **MICROSOFT,
        "client_secret": "sample-entra-secret",
        # The object id, the same for every app registered in the tenant.
        "subject_source": "oid",
        "mapper_url": mapper,
    }
    # Nothing else changes, registration least of all.
    normalized = _normalize(rendered, PROD_URLS)
    assert _without_sso(normalized["selfservice"]) == _without_sso(without["selfservice"])
    assert {k: v for k, v in normalized.items() if k != "selfservice"} == {
        k: v for k, v in without.items() if k != "selfservice"
    }
    assert rendered["selfservice"]["flows"]["registration"] == {"enabled": False}


@pytest.mark.parametrize(
    "tenant",
    [
        "organizations",
        "common",
        "Common",
        " consumers",
        # `consumers` by its GUID: the issuer of every personal Microsoft account.
        "9188040d-6c67-4c5b-b112-36a304b66dad",
    ],
)
def test_kratos_refuses_a_multi_tenant_entra_provider(tenant):
    """D20 (plan §9.2): a multi-tenant issuer would let another tenant's
    accounts, or personal ones, satisfy "SSO required"."""
    provider = {**MICROSOFT, "microsoft_tenant": tenant}
    with pytest.raises(jinja2.UndefinedError, match=r"never .*\(D20\)"):
        _render("kratos.yml.j2", kratos_oidc_providers=[provider])


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"microsoft_tenant": "hku.onmicrosoft.com"}, "a lowercase GUID"),
        ({"scope": ["openid", "email"]}, "needs profile"),
        ({"id": "hku.entra"}, "lowercase letters, digits and hyphens"),
        ({"id": "HKU"}, "lowercase letters, digits and hyphens"),
        ({"id": "no-secret"}, "add kratos_oidc.no-secret.client_secret to secrets.yaml"),
        ({"provider": "google"}, "generic or microsoft"),
        ({"provider": "generic", "issuer_url": "http://idp.example"}, "https issuer"),
        ({"scope": ["profile"]}, "needs openid"),
        # A string passes `'openid' in scope`, and `| list` would split it.
        ({"scope": "openid profile email"}, "scope is a list of strings"),
        ({"scope": ["openid", "profile", 1]}, "scope is a list of strings"),
        ({"scope": {"openid": True, "profile": True}}, "scope is a list of strings"),
        ({"label": None}, "label must be a string"),
        ({"label": ""}, "label must be a string"),
        ({"client_id": 12345}, "client_id must be a string"),
    ],
)
def test_kratos_refuses_a_provider_it_cannot_use(change, reason):
    provider = {**MICROSOFT, **change}
    with pytest.raises(jinja2.UndefinedError, match=re.escape(reason)):
        _render("kratos.yml.j2", kratos_oidc_providers=[provider])


@pytest.mark.parametrize("key", ["label", "client_id"])
def test_kratos_refuses_a_provider_missing_a_string(key):
    provider = {k: v for k, v in GENERIC.items() if k != key}
    with pytest.raises(jinja2.UndefinedError, match=f"{key} must be a string"):
        _render("kratos.yml.j2", kratos_oidc_providers=[provider])


def test_kratos_refuses_two_providers_with_one_id():
    providers = [GENERIC, {**MICROSOFT, "id": GENERIC["id"]}]
    with pytest.raises(jinja2.UndefinedError, match="the same id"):
        _render("kratos.yml.j2", kratos_oidc_providers=providers)


def test_each_client_secret_comes_from_secrets_yaml_by_provider_id():
    """kratos.yml.j2 asks for kratos_oidc.<id>.client_secret in secrets.yaml,
    and locals.tf puts exactly those in the vault's KRATOS_OIDC_CLIENT_SECRETS."""
    locals_tf = (DEPLOY / "locals.tf").read_text()
    assert 'startswith(key, "kratos_oidc.") && endswith(key, ".client_secret")' in locals_tf
    assert "KRATOS_OIDC_CLIENT_SECRETS = local.kratos_oidc_client_secrets" in locals_tf


def test_the_playbook_ships_every_file_kratos_reads():
    """Each file:// the production config names is copied next to it, and
    counts towards the checksum that recreates Kratos when it changes."""
    rendered = _render("kratos.yml.j2", kratos_oidc_providers=[GENERIC, MICROSOFT])
    named = set(re.findall(r"file:///etc/config/kratos/([\w.-]+)", rendered))
    assert "oidc.jsonnet" in named
    playbook = yaml.safe_load((DEPLOY / "ansible/playbook.yml").read_text())
    block = next(task["block"] for task in playbook[0]["tasks"] if "block" in task)
    (copy,) = [task for task in block if task.get("register") == "kratos_files"]
    assert named <= set(copy["loop"])
    for name in copy["loop"]:
        assert (ROOT / "ory/kratos" / name).is_file(), name
    (env,) = [task for task in block if task["name"] == "Render .env"]
    checksum = env["vars"]["kratos_config_checksum"]
    assert "kratos_files.results" in checksum and "ory_config.results" in checksum


def test_dev_sso_is_opt_in_and_never_registers(compose):
    """Dev's Kratos has SSO off and no mock IdP unless docker-compose.sso.yml
    is added, which turns the OIDC method on and runs the mock IdP behind
    `dev-clinic`. The mock derives its issuer from the Host header, so
    Kratos and the browser must reach it at one URL: it shares Kratos's
    network namespace, and Kratos publishes its port."""
    dev = yaml.safe_load((ROOT / "ory/kratos/kratos.yml").read_text())
    assert dev["selfservice"]["flows"]["registration"] == {"enabled": False}
    oidc = dev["selfservice"]["methods"]["oidc"]
    assert oidc["enabled"] is False
    assert _schema_problems(oidc) == []
    (provider,) = oidc["config"]["providers"]
    assert provider["id"] == "dev-clinic"
    assert provider["issuer_url"] == "http://localhost:8090/dev-clinic"
    assert provider["mapper_url"] == "file:///etc/config/kratos/oidc.jsonnet"

    # Without the override: no mock IdP, no port 8090, no OIDC.
    base, _ = compose
    kratos = base["services"]["kratos"]
    assert "mock-idp" not in base["services"]
    assert not [port for port in kratos["ports"] if port.endswith(":8090")]
    assert not [key for key in kratos["environment"] if key.startswith("SELFSERVICE_")]

    sso = yaml.safe_load((ROOT / "docker-compose.sso.yml").read_text())["services"]
    # Kratos reads a config key from the environment by its path, upper-cased
    # and joined with underscores.
    enabled = "_".join(["selfservice", "methods", "oidc", "enabled"]).upper()
    assert sso["kratos"]["environment"] == {enabled: "true"}
    assert sso["kratos"]["ports"] == ["127.0.0.1:${MOCK_IDP_PORT:-8090}:8090"]
    idp = sso["mock-idp"]
    assert idp["profiles"] == kratos["profiles"] == ["ory"]
    assert idp["network_mode"] == "service:kratos"
    port = idp["environment"]["SERVER_PORT"]
    assert port == "8090"
    assert provider["issuer_url"].startswith(f"http://localhost:{port}/")


def test_caddy_logs_keep_no_header_and_no_secret_in_urls(caddy):
    """Both of Caddy's logs, the access log and its own (which writes a
    failed request whole), drop every request and response header, and the
    access log adds back a few by name (#239's reviews: a list of headers
    to hide missed one after another). Every query value and the capture
    and doctor-onboarding links' path tokens are hidden in the URL and the
    Location kept: OAuth2 codes, LiveKit's access_token and patient searches
    would otherwise sit in the journal for 90 days."""
    prod, _, group_vars = caddy
    pattern = group_vars["caddy_log_redact"]
    redacted = f'regexp "{pattern}" "${{1}}${{2}}${{3}}REDACTED"'
    expected = {
        "wrap json",
        f"request>uri {redacted}",
        "request>headers delete",
        "resp_headers delete",
        f"location {redacted}",
    }

    filters = re.findall(r"^\t\tformat filter \{\n(.*?)\n\t\t\}", prod, re.S | re.M)
    assert len(filters) == 2  # Caddy's own log, then the access log
    for body in filters:
        assert {line.strip() for line in body.splitlines() if line.strip()} == expected
    # Every log_append, at any depth and with any matcher, is one of these.
    appended = [line.strip() for line in prod.splitlines() if "log_append" in line]
    assert sorted(appended) == sorted([
        "log_append <user_agent {http.request.header.User-Agent}",
        "log_append <origin {http.request.header.Origin}",
        "log_append <sec_fetch_site {http.request.header.Sec-Fetch-Site}",
        "log_append request_id {http.response.header.X-Request-Id}",
        "log_append retry_after {http.response.header.Retry-After}",
        "log_append location {http.response.header.Location}",
    ])  # fmt: skip

    redact = re.compile(pattern)

    def logged(uri: str) -> str:
        return redact.sub(lambda m: "".join(g or "" for g in m.groups()) + "REDACTED", uri)

    assert logged("/livekit/rtc?access_token=eyJ.a.b&auto_subscribe=1") == (
        "/livekit/rtc?access_token=REDACTED&auto_subscribe=REDACTED"
    )
    assert logged("/api/patients?search=Kamala%20Silva") == "/api/patients?search=REDACTED"
    assert logged("/api/auth/callback?code=c&state=s") == "/api/auth/callback?code=REDACTED&state=REDACTED"
    assert logged("/livekit/rtc?eyJ.a.b&x=1") == "/livekit/rtc?REDACTED&x=REDACTED"
    assert logged("/x?=v&tok") == "/x?=REDACTED&REDACTED"
    assert logged("https://h.example/capture/tok-1?search=K") == "REDACTED?search=REDACTED"
    for path in ("/capture/", "/api/capture/", "/doctor-onboarding/", "/api/doctor-onboarding/"):
        assert logged(f"{path}tok-123") == f"{path}REDACTED", path
        for raw in (path + "/tok-123", path.replace("c", "%63") + "tok-123",
                    path + "./tok-123", path + "unused/../tok-123", path + "%2Ftok-123"):
            assert logged(raw + "?code=secret") == "REDACTED?code=REDACTED", raw
    assert logged("/api/patients/42") == "/api/patients/42"

    # Every path, in the api or the app, that takes a secret in a segment
    # (named like token, code, secret, key or password) comes out hidden.
    # The api's (Caddy serves it under /api): its OpenAPI schema, and its
    # source, for what the schema leaves out (WebSockets, hidden routes).
    # Then the app's pages and route handlers, catch-all segments included.
    from app.main import app as api

    secret = re.compile(r"token|code|secret|key|password", re.IGNORECASE)

    def takes_secret(path: str) -> bool:
        return any(secret.search(param) for param in re.findall(r"\{(\w+)", path))

    paths = ["/api" + path for path in api.openapi()["paths"] if takes_secret(path)]
    declares = {"get", "post", "put", "patch", "delete", "head", "options", "api_route", "websocket",
                "add_api_route", "add_api_websocket_route"}  # fmt: skip
    for module in (ROOT / "backend/app").rglob("*.py"):
        tree = ast.parse(module.read_text())
        prefixes = {
            target.id: keyword.value.value
            for node in ast.walk(tree)
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)
            and getattr(node.value.func, "id", getattr(node.value.func, "attr", "")) == "APIRouter"
            for keyword in node.value.keywords
            if keyword.arg == "prefix" and isinstance(keyword.value, ast.Constant)
            for target in node.targets
            if isinstance(target, ast.Name)
        }  # fmt: skip
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in declares and isinstance(node.func.value, ast.Name)):
                continue  # fmt: skip
            path = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "path"), None)
            if isinstance(path, ast.Constant) and isinstance(path.value, str) and takes_secret(path.value):
                paths.append("/api" + prefixes.get(node.func.value.id, "") + path.value)
    app = ROOT / "frontend/src/app"
    for page in app.rglob("*"):
        if page.stem not in ("page", "route") or page.suffix not in (".tsx", ".ts", ".jsx", ".js", ".mdx"):
            continue
        segments = [
            re.sub(r"^\[+(?:\.\.\.)?(\w+)\]+$", r"{\1}", s)
            for s in page.parent.relative_to(app).parts
            if not s.startswith(("(", "@"))
        ]
        if any(secret.search(param) for s in segments for param in re.findall(r"^\{(\w+)\}$", s)):
            paths.append("/" + "/".join(segments))
    assert len(paths) >= 4, paths
    for path in paths:
        sample = re.sub(r"\{(\w+)\}", lambda m: "S3CRET" if secret.search(m.group(1)) else "1", path)
        assert "S3CRET" not in logged(sample), path


def _tasks(items):
    """Every task in a play's tasks, blocks flattened, in order."""
    for item in items:
        if "block" in item:
            yield from _tasks(item["block"])
        else:
            yield item


def test_caddy_is_checked_with_its_image_on_every_deploy():
    """The template's validate runs only when the Caddyfile changes, and
    with the image cached before the pull. So the Caddyfile is checked
    again with the image just pulled, on every deploy, before `up`
    recreates Caddy (#239's reviews): a new docker_image_caddy, a tag CI
    moved, or an image without the rate-limit module stops the deploy."""
    play = yaml.safe_load((DEPLOY / "ansible/playbook.yml").read_text())[0]
    tasks = list(_tasks(play["tasks"]))
    names = [task.get("name") for task in tasks]
    render = tasks[names.index("Render Caddyfile")]
    check_name = "Check the Caddyfile with the pulled Caddy image"
    check = tasks[names.index(check_name)]
    validate = render["ansible.builtin.template"]["validate"]
    assert "{{ docker_image_caddy }}" in validate
    assert check["ansible.builtin.command"]["cmd"] == validate.replace("%s", "{{ app_dir }}/Caddyfile")
    assert "when" not in check
    assert check["changed_when"] is False
    order = [names.index(n) for n in ("Render Caddyfile", "Pull latest images", check_name, "Bring the stack up")]
    assert order == sorted(order)
    # Nothing between the pull and the check starts Caddy.
    between = tasks[names.index("Pull latest images") + 1 : names.index(check_name)]
    assert between == []


def test_caddy_uses_the_same_image_for_validation_and_compose(compose):
    _, prod = compose
    assert prod["services"]["caddy"]["image"] == "${DOCKER_IMAGE_CADDY}"
    assert "DOCKER_IMAGE_CADDY={{ docker_image_caddy }}" in (TEMPLATES / "env.j2").read_text()
    assert re.search(r"docker_image_caddy\s*= var.docker_image_caddy", (DEPLOY / "locals.tf").read_text())


def test_postgres_password_is_synced_before_ory_initialization():
    play = yaml.safe_load((DEPLOY / "ansible/playbook.yml").read_text())[0]
    names = [task["name"] for task in _tasks(play["tasks"])]
    assert (names.index("Start the database")
            < names.index("Keep the database password in step with .env")
            < names.index("Create the app, kratos and hydra roles and databases"))


def test_deploy_workflow_passes_ory_migrate_upgrade_only_when_ticked():
    """#268: the Deployment workflow exposes a boolean ory_migrate_upgrade
    input (default false) and passes -e ory_migrate_upgrade=true to Ansible
    only when ticked, so a normal apply still stops before upgrade migrations."""
    workflow = yaml.safe_load((ROOT / ".github/workflows/deploy.yml").read_text())
    # PyYAML parses top-level `on:` as boolean True.
    inputs = workflow[True]["workflow_dispatch"]["inputs"]
    opt = inputs["ory_migrate_upgrade"]
    assert opt["type"] == "boolean"
    assert opt["default"] is False
    assert opt["required"] is False

    steps = workflow["jobs"]["deploy"]["steps"]
    (ansible,) = [step for step in steps if step.get("name") == "Run Ansible playbook"]
    assert ansible["env"]["ORY_MIGRATE_UPGRADE"] == "${{ inputs.ory_migrate_upgrade }}"
    run = ansible["run"]
    assert 'if [ "${ORY_MIGRATE_UPGRADE}" = "true" ]; then' in run
    assert "EXTRA_ARGS+=(-e ory_migrate_upgrade=true)" in run
    assert '"${EXTRA_ARGS[@]}"' in run
    # Never passed unconditionally outside the guard.
    assert run.count("ory_migrate_upgrade=true") == 1
