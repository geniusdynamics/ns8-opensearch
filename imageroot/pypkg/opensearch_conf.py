#
# Copyright (C) 2026 Nethesis S.r.l.
# SPDX-License-Identifier: GPL-3.0-or-later
#

"""Render the OpenSearch and OpenSearch Dashboards configuration files.

The files are written under the module state directory and mounted read-only
into the containers:

- opensearch.env: engine settings passed as environment variables. The
  official entrypoint turns every dotted variable into an OpenSearch setting
  (e.g. discovery.type=single-node) and installs the demo security
  configuration (certificates, admin password hash) on first start.
- security/config.yml, security/roles_mapping.yml: applied to the security
  index by bin/apply-security-config with securityadmin.sh.
- opensearch_dashboards.yml: Dashboards settings. Secrets are not written
  here: the file references OIDC_CLIENT_SECRET and
  OPENSEARCH_INITIAL_ADMIN_PASSWORD, expanded by Dashboards from the
  container environment.
"""

import os
import sys

import agent

DEFAULT_HEAP_MB = 1024


def state(*parts):
    return os.path.join(os.environ["AGENT_STATE_DIR"], *parts)


def write_file(path, text, mode=0o644):
    """Write atomically, so a container never reads a partial file."""
    tmp = path + ".tmp"
    with open(tmp, "w") as fp:
        fp.write(text)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def quote(value):
    """A single-quoted YAML scalar."""
    return "'" + str(value).replace("'", "''") + "'"


def heap_mb():
    return int(os.environ.get("OPENSEARCH_HEAP_MB") or DEFAULT_HEAP_MB)


def http2https():
    return os.environ.get("TRAEFIK_HTTP2HTTPS") == "True"


def sso_enabled():
    return os.environ.get("SSO_ENABLED") == "true"


def allow_mmap():
    """Whether the host lets OpenSearch memory-map its indexes.

    A rootless module cannot raise vm.max_map_count; below the required
    value OpenSearch falls back to the non-mmap storage type.
    """
    try:
        with open("/proc/sys/vm/max_map_count") as fp:
            return int(fp.read().strip()) >= 262144
    except (OSError, ValueError):
        return False


def render_opensearch():
    """Write opensearch.env, security/config.yml and security/roles_mapping.yml."""
    settings = [
        f"OPENSEARCH_JAVA_OPTS=-Xms{heap_mb()}m -Xmx{heap_mb()}m",
        "discovery.type=single-node",
        "cluster.name=ns8-opensearch",
        f"node.name={os.environ['MODULE_ID']}",
        "bootstrap.memory_lock=false",
    ]
    if not allow_mmap():
        print(agent.SD_WARNING + "vm.max_map_count is too low: memory mapping is disabled "
              "(set vm.max_map_count=262144 on the node to enable it)", file=sys.stderr)
        settings.append("node.store.allow_mmap=false")
    write_file(state("opensearch.env"), "\n".join(settings) + "\n")

    os.makedirs(state("security"), exist_ok=True)
    write_file(state("security", "config.yml"), security_config())
    write_file(state("security", "roles_mapping.yml"), roles_mapping())


def sso_issuer():
    """The OIDC issuer when single sign-on is enabled and configured."""
    if not sso_enabled():
        return ""
    issuer = os.environ.get("SSO_ISSUER", "").rstrip("/")
    if not issuer:
        print(agent.SD_WARNING + "single sign-on is enabled without an issuer: "
              "open the Settings page and save again", file=sys.stderr)
    return issuer


def security_config():
    openid = ""
    issuer = sso_issuer()
    if issuer:
        # NS8 identity providers put the user's directory groups in "groups":
        # roles_mapping.yml maps them to security roles.
        openid = f"""      openid_auth_domain:
        description: "Authenticate via OpenID Connect"
        http_enabled: true
        transport_enabled: false
        order: 0
        http_authenticator:
          type: openid
          challenge: false
          config:
            subject_key: preferred_username
            roles_key: groups
            openid_connect_url: {quote(issuer + '/.well-known/openid-configuration')}
        authentication_backend:
          type: noop
"""
    # Non-challenging authenticators first, the challenging basic one last.
    return f"""_meta:
  type: "config"
  config_version: 2

config:
  dynamic:
    http:
      anonymous_auth_enabled: false
      xff:
        enabled: false
    authc:
{openid}      basic_internal_auth_domain:
        description: "Authenticate via HTTP Basic against internal users database"
        http_enabled: true
        transport_enabled: true
        order: 1
        http_authenticator:
          type: basic
          challenge: true
        authentication_backend:
          type: intern
    authz: {{}}
"""


def roles_mapping():
    admin_group = os.environ.get("SSO_ADMIN_GROUP", "").strip() if sso_enabled() else ""
    admin_roles = ["admin"]
    if admin_group:
        admin_roles.append(admin_group)
    admin = "".join(f"  - {quote(role)}\n" for role in admin_roles)
    return f"""_meta:
  type: "rolesmapping"
  config_version: 2

all_access:
  reserved: false
  backend_roles:
{admin}  description: "Administrators of OpenSearch"

kibana_user:
  reserved: false
  users:
  - "*"
  description: "Every authenticated user can use OpenSearch Dashboards"
"""


def render_dashboards():
    """Write opensearch_dashboards.yml."""
    lines = [
        "# Written by configure-module: do not edit, it is regenerated",
        "server.host: \"0.0.0.0\"",
        "server.port: 5601",
        f"server.name: {quote(os.environ['MODULE_ID'])}",
        "opensearch.hosts: [\"https://127.0.0.1:9200\"]",
        "opensearch.ssl.verificationMode: none",
        "opensearch.username: \"admin\"",
        "opensearch.password: \"${OPENSEARCH_INITIAL_ADMIN_PASSWORD}\"",
        "opensearch.requestHeadersWhitelist: [\"securitytenant\", \"Authorization\"]",
        "opensearch_security.multitenancy.enabled: true",
        "opensearch_security.multitenancy.tenants.preferred: [\"Private\", \"Global\"]",
        "opensearch_security.readonly_mode.roles: [\"kibana_read_only\"]",
        f"opensearch_security.cookie.secure: {str(http2https() or sso_enabled()).lower()}",
    ]
    if sso_issuer():
        host = os.environ.get("TRAEFIK_HOST", "")
        # OSD rejects login over plain http: configure-module requires
        # http2https with single sign-on.
        lines += [
            "opensearch_security.auth.type: [\"basicauth\", \"openid\"]",
            "opensearch_security.auth.multiple_auth_enabled: true",
            f"opensearch_security.openid.connect_url: {quote(sso_issuer() + '/.well-known/openid-configuration')}",
            f"opensearch_security.openid.client_id: {quote(os.environ['SSO_CLIENT_ID'])}",
            "opensearch_security.openid.client_secret: \"${OIDC_CLIENT_SECRET}\"",
            f"opensearch_security.openid.base_redirect_url: {quote('https://' + host)}",
            "opensearch_security.openid.scope: \"openid profile email\"",
            "opensearch_security.openid.header: \"Authorization\"",
        ]
    write_file(state("opensearch_dashboards.yml"), "\n".join(lines) + "\n")
