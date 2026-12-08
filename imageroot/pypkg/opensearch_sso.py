#
# Copyright (C) 2026 Nethesis S.r.l.
# SPDX-License-Identifier: GPL-3.0-or-later
#

"""Single sign-on for OpenSearch and OpenSearch Dashboards through an NS8
identity provider.

An IdP module (ns8-idp, ns8-keycloak, ns8-lemonldapng, ...) advertises an
"oidc" service. This module registers an OIDC client with it through the
standard register-client action, then writes the provider into the OpenSearch
security configuration (openid_auth_domain) and Dashboards settings.

The saved settings live in state/environment (no secret). The client secret
lives in state/oidc.env (mode 0600), which is backed up: it cannot be obtained
again without registering a new client.
"""

import json
import os
import re
import sys

from urllib.parse import urlsplit

import agent

CALLBACK = "/auth/openid/login"
IDP_MODULES = re.compile(r"(?:idp|keycloak|lemonldapng)[0-9]+")


def oidc_env_path():
    return os.path.join(os.environ["AGENT_STATE_DIR"], "oidc.env")


def load():
    """The saved settings, written by store()."""
    return {
        "enabled": os.environ.get("SSO_ENABLED") == "true",
        "provider": os.environ.get("SSO_PROVIDER", ""),
        "domain": os.environ.get("SSO_DOMAIN", ""),
        "issuer": os.environ.get("SSO_ISSUER", ""),
        "client_id": os.environ.get("SSO_CLIENT_ID", ""),
        "name": os.environ.get("SSO_NAME", ""),
        "host": os.environ.get("SSO_HOST", ""),
        "admin_group": os.environ.get("SSO_ADMIN_GROUP", ""),
    }


def load_secret():
    """The saved OIDC client secret, if any (never shown to the UI)."""
    try:
        return agent.read_envfile(oidc_env_path()).get("OIDC_CLIENT_SECRET", "")
    except OSError:
        return ""


def write_secret(secret):
    path = oidc_env_path()
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fp:
        fp.write(f"OIDC_CLIENT_SECRET={secret}\n")
    os.replace(tmp, path)


def store(config):
    agent.set_env("SSO_ENABLED", "true" if config.get("enabled") else "false")
    agent.set_env("SSO_PROVIDER", config.get("provider", ""))
    agent.set_env("SSO_DOMAIN", config.get("domain", ""))
    agent.set_env("SSO_ISSUER", config.get("issuer", ""))
    agent.set_env("SSO_CLIENT_ID", config.get("client_id", ""))
    agent.set_env("SSO_NAME", config.get("name", ""))
    agent.set_env("SSO_HOST", config.get("host", ""))
    agent.set_env("SSO_ADMIN_GROUP", config.get("admin_group", ""))
    if "client_secret" in config:
        # Written only when the client was registered again: an unchanged
        # configuration keeps the saved secret.
        write_secret(config["client_secret"] if config.get("enabled") else "")
    elif not os.path.exists(oidc_env_path()):
        # The Dashboards unit always reads this file.
        write_secret("")


def invalid(field, error):
    agent.set_status("validation-failed")
    json.dump([{"field": field, "parameter": field, "error": error}], sys.stdout)
    sys.exit(3)


def providers():
    """The NS8 identity providers that serve a user domain, as the IdP
    modules advertise them on the oidc service."""
    from agent.ldapproxy import Ldapproxy

    rdb = agent.redis_connect(use_replica=True)
    records = agent.list_service_providers(rdb, "oidc", "http", sortby="module_seq_asc")
    if not records:
        return []
    domains = sorted(Ldapproxy().get_domains_list())
    result = []
    for record in records:
        module = record.get("module_id", "")
        uuid = record.get("module_uuid")
        prefix = record.get("issuer_url_prefix", "")
        host = record.get("host", "")
        if not uuid or not IDP_MODULES.fullmatch(module):
            continue
        try:
            if not host or urlsplit(prefix).netloc != host or not prefix.startswith(f"https://{host}/") or not prefix.endswith("/"):
                continue
        except ValueError:
            continue
        served_domains = [domain for domain in domains if not record.get("domain") or domain == record["domain"]]
        if served_domains:
            result.append({"id": uuid, "module": module, "label": record.get("ui_name") or module,
                           "prefix": prefix, "domains": served_domains})
    return result


def resolve(request, apply=False):
    """The SSO settings for a configure-module request: validate, register the
    client with the IdP (when apply) and return the new configuration."""
    previous = load()
    if "enabled" not in request:
        # An older API client, or a restore/clone call: keep the saved choice
        request = {key: previous[key] for key in ("enabled", "provider", "domain", "admin_group")}
    if not request.get("enabled"):
        return {**previous, "enabled": False}

    host = os.environ.get("TRAEFIK_HOST", "")
    client_id = os.environ["MODULE_ID"]
    endpoint = next((p for p in providers() if p["id"] == request.get("provider")), None)
    domain = request.get("domain", "")
    issuer = endpoint["prefix"] + domain if endpoint else ""
    result = {
        "enabled": True, "provider": request.get("provider", ""), "domain": domain,
        "issuer": issuer, "client_id": client_id, "host": host,
        "name": endpoint["label"][:100] if endpoint else previous["name"],
        "admin_group": (request.get("admin_group") or "").strip(),
    }
    # Unchanged settings are kept as they are: a restore works while the IdP
    # is offline, and a save does not re-register the client for nothing.
    if (previous["enabled"] and previous["provider"] == result["provider"]
            and previous["domain"] == domain and previous["client_id"] == client_id
            and issuer in ("", previous["issuer"]) and previous["host"] in ("", host)):
        if result["admin_group"] != previous["admin_group"]:
            return result
        return previous

    if os.environ.get("TRAEFIK_HTTP2HTTPS", "True") != "True":
        # OpenID Connect needs the https address of the module, and Dashboards
        # refuses to log in over plain http.
        invalid("sso", "sso_https_required")
    if not endpoint:
        invalid("sso_provider", "sso_provider_unavailable")
    if domain not in endpoint["domains"]:
        invalid("sso_domain", "sso_domain_unavailable")
    if not apply:
        return result

    rdb = agent.redis_connect()
    bound = agent.get_bound_domain_list(rdb)
    added = domain not in bound
    if added and not agent.bind_user_domains([*bound, domain]):
        invalid("sso_domain", "sso_registration_failed")
    try:
        response = agent.tasks.run(
            f"module/{endpoint['module']}", "register-client",
            data={"domain": domain, "redirect_uris": [f"https://{host}{CALLBACK}"],
                  "post_logout_redirect_uris": [f"https://{host}/"]},
            extra={"isNotificationHidden": True},
        )
    except Exception as ex:
        print(agent.SD_ERR + f"register-client failed: {ex}", file=sys.stderr)
        response = {}
    output = response.get("output") or {}
    if (response.get("exit_code") != 0 or output.get("client_id") != client_id
            or output.get("issuer") != issuer or output.get("realm") != domain
            or not isinstance(output.get("client_secret"), str) or not output["client_secret"]):
        if added:
            agent.bind_user_domains(bound)
        invalid("sso_provider", "sso_registration_failed")
    result["client_secret"] = output["client_secret"]
    return result


def public():
    """The settings the UI reads: never the client secret."""
    config = load()
    return {key: config[key] for key in ("enabled", "provider", "domain", "issuer", "client_id", "name", "admin_group")}
