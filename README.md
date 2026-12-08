# ns8-opensearch

[OpenSearch](https://opensearch.org/) is a distributed search and analytics
engine, with [OpenSearch Dashboards](https://opensearch.org/docs/latest/dashboards/)
as its web interface. This module runs both on
[NethServer 8](https://github.com/NethServer/ns8-core) in a rootless Podman pod,
behind Traefik.

- **OpenSearch Dashboards** is published at the module URL (`https://<host>`).
- **The OpenSearch REST API** is a private service for other modules, reached
  on the cluster WireGuard VPN (see [Use from another module](#use-from-another-module)).

The engine keeps its data in the `opensearch-data` Podman volume. The security
plugin is enabled: the API and Dashboards use HTTPS with the demo certificates
shipped by the upstream image, and the administrator password is generated when
the instance is created.

## Install

Instantiate the module with:

    add-module ghcr.io/geniusdynamics/opensearch:latest 1

The output of the command returns the instance name. Example:

    {"module_id": "opensearch1", "image_name": "opensearch", "image_url": "ghcr.io/geniusdynamics/opensearch:latest"}

## Configure

Let's assume the instance is named `opensearch1`.

    api-cli run configure-module --agent module/opensearch1 --data - <<EOF
    {
      "host": "search.example.org",
      "http2https": true,
      "lets_encrypt": false,
      "heap_mb": 1024
    }
    EOF

The above command:

- starts the OpenSearch engine and OpenSearch Dashboards
- configures a Traefik virtual host for Dashboards
- publishes the API as a cluster service

Options:

- `host`: the public hostname (required)
- `http2https`: force HTTPS (default true)
- `lets_encrypt`: request a Let's Encrypt certificate
- `heap_mb`: JVM heap of the engine, 512-8192 (default 1024)
- `sso`: optional single sign-on settings, see below

The same settings are available in the module UI.

### Administrator credentials

The `admin` password is generated at installation and saved in
`state/passwords.env`:

    runagent -m opensearch1 cat state/passwords.env

Use it to sign in to Dashboards and to call the REST API. Keep a copy: it is in
the module backup, but a lost volume cannot be recovered otherwise.

## Single sign-on (optional)

Users can sign in to OpenSearch Dashboards through an NS8 identity provider
over OpenID Connect. In the module settings enable **Single sign-on**, choose
the provider and the user domain, and save. Any IdP module advertising the
`oidc` service works: `ns8-idp`, Keycloak and LemonLDAP::NG are the ones known
to this module.

- The module registers itself as an OIDC client on the IdP with the standard
  `register-client` action (client ID: the module ID; callback:
  `https://<host>/auth/openid/login`).
- It binds the user domain to this module if it is not already.
- Every directory group of the signed-in user becomes an OpenSearch backend
  role. Members of the **Administrator group** (optional setting) get the
  `all_access` role; every other authenticated user can use Dashboards
  (`kibana_user`).
- HTTPS redirection must be on.

The client secret is kept in `state/oidc.env` (mode 0600, backed up) and never
returned to the UI. Local `admin` sign-in always remains available.

When the identity provider changes its address, issuer or domain, the
`service-oidc-changed` event handler re-registers the client and re-applies the
configuration.

## Use from another module

This module publishes the OpenSearch REST API as an NS8 service provider:

    module/opensearch1/srv/tcp/opensearch

with `host` (cluster VPN address), `port`, `protocol`, `url` and `uuid`. When
the endpoint changes the module fires `service-opensearch-changed`:

    import agent

    rdb = agent.redis_connect(use_replica=True)
    providers = agent.list_service_providers(rdb, "opensearch", "tcp")

A consumer obtains scoped credentials (a dedicated user, role and index
prefix) with the `register-consumer` action. Declare the authorization in the
consumer's `build-images.sh`:

    --label="org.nethserver.authorizations=opensearch@any:consumer"

then call:

    api-cli run module/opensearch1/register-consumer --data '{"consumer_module_id": "nextcloud1", "index_prefix": "nextcloud"}'

(`consumer_module_id` is accepted only outside a module task: a calling module
is identified by its task context and may not claim another identity.)

The output holds `host`, `port`, `protocol`, `username`, `password`,
`index_prefix`, `provider_module_id` and `provider_module_uuid`: the user can
manage the indexes matching `<index_prefix>*`. The password is returned only
once; a repeated call replaces it. To remove the user, the role and the
dependency record:

    api-cli run module/opensearch1/unregister-consumer --data '{"consumer_module_id": "nextcloud1"}'

### Dependency tracking and SBOM

- The Redis set `module/opensearch1/dependents` lists the modules consuming
  this instance; the consumer records the reverse link in its own
  `module/<id>/dependencies` set and in `state/dependencies.json`.
- At the end of every `configure-module`, `push-sbom` builds a CycloneDX 1.5
  SBOM of this instance (root `ns8:<MODULE_UUID>`, plus its live upstream
  dependencies) and saves it to `state/sbom/live-sbom.json`.
- If OWASP Dependency-Track is configured, the SBOM is uploaded to it. The
  URL and API key come from `state/sbom.env` (`DTRACK_URL`,
  `DTRACK_API_KEY`), the cluster-wide Redis hash `cluster/sbom_telemetry`
  (`url`, `api_key`), or a discovered `dependencytrack`/`http` service. The
  upload never fails the configuration: without Dependency-Track the SBOM is
  only saved locally.
- The base SBOM of the runtime images is generated at build time under
  `imageroot/etc/ns8-sbom/` (`syft` or `trivy` when available).

Cluster-wide telemetry setup, once:

    redis-cli -p 6379 HSET cluster/sbom_telemetry url "https://dtrack.example.org" api_key "odt_..."

## Get the configuration

    api-cli run get-configuration --agent module/opensearch1

It returns `host`, `http2https`, `lets_encrypt`, `heap_mb`, the saved `sso`
settings (never the client secret) and the available `sso_providers`.

## Uninstall

    remove-module --no-preserve opensearch1

## Update

    api-cli run update-module --data '{"module_url":"ghcr.io/geniusdynamics/opensearch:latest","instances":["opensearch1"],"force":true}'

## Backup and restore

Backed up: the `opensearch-data` volume, `state/passwords.env` and
`state/oidc.env`. The configuration files are regenerated by
`configure-module`, also during a restore.

## Debug

- Environment of the instance:

      runagent -m opensearch1 env

- Inspect the containers:

      runagent -m opensearch1
      podman ps
      podman exec opensearch-app env
      podman exec -ti opensearch-app bash

- OpenSearch administrator credentials:

      runagent -m opensearch1 cat state/passwords.env

- API with the administrator password:

      runagent -m opensearch1
      curl -k -u admin:"$OPENSEARCH_INITIAL_ADMIN_PASSWORD" https://127.0.0.1:$OPENSEARCH_PORT

## Testing

Test the module using the `test-module.sh` script:

    ./test-module.sh <NODE_ADDR> ghcr.io/geniusdynamics/opensearch:latest

The tests are made using [Robot Framework](https://robotframework.org/).

## UI translation

Translated with [Weblate](https://hosted.weblate.org/projects/ns8/).
