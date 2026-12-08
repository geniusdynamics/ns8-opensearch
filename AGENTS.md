# NS8 Module — Architecture Guide

> **Before starting work, read the matching guide:**
> - **Backend** (actions, events, systemd, Python/bash, Redis, backup) → **read `AGENTS-backend.md`**
> - **Frontend** (`ui/`, Vue 2, Vuex, Carbon, `ns8-ui-lib`) → **read `AGENTS-frontend.md`**
>
> These are not auto-loaded. Read the relevant file with the Read tool before writing any code in that layer.

## Platform Overview
NS8 is a modular Linux server platform. Each module runs in a Podman container,
rootless by default. Some modules require rootful mode — declared in `build-images.sh`
via `--label="org.nethserver.rootfull=1"`.


## Container image versions and Renovate

Third-party images pulled at runtime are declared in `build-images.sh` via:
```bash
--label="org.nethserver.images=docker.io/mariadb:11.4.12 docker.io/xwiki:16.10.18-mariadb-tomcat"
```

**RULE: always use a fully pinned version tag — never a floating tag like `lts`, `latest`, or `11.4-lts`.**
Renovate reads this label to track upstream releases and open automatic update PRs.
A floating tag gives Renovate nothing to compare against — updates are silently skipped.

Correct: `mariadb:11.4.12`, `nginx:1.27.5`
Wrong: `mariadb:11.4-lts`, `nginx:latest`

**RULE: never invent or guess a version tag. Always verify the tag exists before using it.**
Check available tags on Docker Hub before writing any image reference:
```bash
# List available tags for an image
curl -s "https://hub.docker.com/v2/repositories/library/mariadb/tags/?page_size=20" \
  | python3 -c "import sys,json; [print(t['name']) for t in json.load(sys.stdin)['results']]"
```
Or browse `https://hub.docker.com/_/mariadb/tags` directly. A non-existent tag silently fails at pull time and breaks the module.

---

## Module directory layout
```
build-images.sh          # Container image build + authorization declarations
imageroot/
  actions/               # Backend action handlers (Python 3 + bash)
  events/                # Event handlers triggered by platform events
  bin/                   # Utility scripts called by actions or systemd
  bin/module-dump-state  # (optional) runs before Restic backup — export DB/data to state/
  bin/module-cleanup-state # (optional) runs after backup — remove temp dump files
  systemd/user/          # Systemd user service units
  update-module.d/       # Upgrade hooks (run on module update)
  etc/state-include.conf # ALL paths to include in Restic backup (state/ and volumes/)
ui/                      # Vue.js 2 frontend
tests/                   # Robot Framework integration tests
```

---

## Authorization model

### Declaring privileges (build-images.sh)
Authorizations are declared as container labels in `build-images.sh`:
```bash
--label="org.nethserver.authorizations=node:fwadm traefik@node:routeadm mail@any:mailadm"
```
Format: `<scope>:<role>`. Multiple roles on the same scope: `node:fwadm,portsadm`.

Other labels modules often need: `org.nethserver.tcp-ports-demand=N` / `udp-ports-demand=N`
(ports given as `TCP_PORT`, `TCP_PORTS`), `org.nethserver.min-core=X.Y.Z` (refuses install on
older core), `org.nethserver.max-per-node=N`, `org.nethserver.flags=...`. Manual page: `images`.

**Scopes:** `node` (node agent), `cluster` (cluster agent), `<module>@node` (first instance on same node), `<module>@any` (all instances of that module).

**Available roles:**

| Role | Defined by | Purpose |
|---|---|---|
| `fwadm` | ns8-core / node | firewall rules (public services, zones, rich rules) |
| `portsadm` | ns8-core / node | port allocation |
| `tunadm` | ns8-core / node | TUN device + fwadm actions |
| `reader` | ns8-core (builtin on every module) | `list-*`, `get-*`, `show-*`, `read-*` |
| `routeadm` | ns8-traefik | manage Traefik routes |
| `certadm` | ns8-traefik | certificate management |
| `fulladm` | ns8-traefik | routeadm + certadm |
| `mailadm` | ns8-mail | master credentials, relay rules, BCC |
| `accountconsumer` | cluster | bind/use a user domain (LDAP) |
| `accountprovider` | cluster | provide a user domain |
| `selfadm` | built-in | module's own actions; core grants only `configure-module` |

The builtin `reader` role needs no grant. For a read-only action, use one of
the `list-`, `get-`, `show-` or `read-` prefixes and readers can run it.
Another module requests it like any role, for example
`mariadb@any:reader`. Every reader can run these actions, so they must
never return passwords or other secrets.

### selfadm — module calling its own actions
Core already puts `configure-module` in the module's `selfadm` role
(`create-module/10selfadm_role`), so restore and clone steps can call it with no grant.
To call any other own action, grant it in `imageroot/actions/create-module/10grants`:
```bash
redis-exec SADD "${AGENT_ID}/roles/selfadm" "action-name"
```
Use this when an action needs to trigger another action of the same module.

## Testing
Robot Framework tests in `tests/`. Run in order by filename: install → test → uninstall.

---

## NS8 Ecosystem Standards: Service Discovery, Dependency Tracking & CycloneDX SBOMs

All modules in this repository family (`ns8-opensearch`, `ns8-graylog`, `ns8-parsedmarc`, `ns8-openbao`, `ns8-kumomta`, etc.) MUST implement the following standardized contract so services auto-discover across `@any` cluster nodes and report live topology to `ns8-dependencytrack`.

### 1. Deterministic Identity & `bom-ref` Convention
- Every module instance identifies itself in CycloneDX SBOMs using:
  - `bom-ref`: `ns8:<MODULE_UUID>`
  - `name`: `<MODULE_ID>` (e.g., `opensearch1`, `graylog1`, `kumomta1`)
  - `properties`: `ns8:module_id`, `ns8:module_uuid`, `ns8:node_id`, `ns8:image_url`
- Because `bom-ref` is derived solely from `MODULE_UUID`, any downstream consumer that discovers an upstream provider via Redis (`agent.list_service_providers`) already possesses the exact `uuid` needed to link to it in its own CycloneDX `dependencies` graph.

### 2. Service Provider Contract (For Modules Offering Services to Other Modules)
- **Network Binding:** Bind inter-module service ports to `${NODE_VPN_IP}:${TCP_PORT}` (WireGuard `wg0`), never `127.0.0.1` alone, so `@any` consumers on other worker nodes can connect. Read the address from Redis: `HGET node/${NODE_ID}/vpn ip_address`.
- **Redis Discovery Key:** Publish `module/${MODULE_ID}/srv/<transport>/<service_name>` containing at minimum:
  - `host` (`NODE_VPN_IP`), `port` (`TCP_PORT`), `protocol`, `node` (`NODE_ID`), `uuid` (`MODULE_UUID`).
- **RBAC Role:** A role is a Redis set the provider creates in its own `create-module` grants, e.g. `redis-exec SADD "${AGENT_ID}/roles/consumer" "register-consumer" "unregister-consumer"`. There is no `org.nethserver.roles.*` label mechanism: consumers request the role with `<provider>@any:consumer` in their own `org.nethserver.authorizations` label.
- **Lifecycle Events:** Publish `module/${MODULE_ID}/event/service-<service_name>-changed` whenever endpoints, TLS, or credentials change, and delete the `srv/*` Redis key in `destroy-module`.

### 3. Service Consumer Contract (For Modules Depending on Other Modules)
- **Authorizations:** Request `<provider>@any:consumer` in `build-images.sh`.
- **Conditional Bindings:** Only bind and record dependencies that are actively enabled in `configure-module`. Persist active upstream bindings (`module_id`, `module_uuid`, `service_name`) in `state/dependencies.json` and in the module's own Redis set `module/${MODULE_ID}/dependencies` (a module can write only its own namespace: the provider records `module/<provider>/dependents`).
- **Event Filtering (`@any` safety):** Event handlers under `imageroot/events/service-<name>-changed/` receive events from ALL instances of `<provider>` in the cluster. Always compare `payload["module_uuid"]` against the bound `module_uuid` in `state/dependencies.json` and exit `0` immediately if they do not match.
- **Cleanup:** On `destroy-module` (or when an optional integration is toggled off in `configure-module`), invoke `unregister-consumer` on the upstream provider and remove the entry from `state/dependencies.json`.

### 4. CycloneDX SBOM Telemetry (`imageroot/bin/push-sbom`)
- **Build-Time Base SBOM:** `build-images.sh` generates one CycloneDX document per runtime image into `imageroot/etc/ns8-sbom/` (with `syft` or `trivy` when available, otherwise a metadata-only document). At runtime they are read from `$AGENT_INSTALL_DIR/etc/ns8-sbom/`.
- **Runtime Topology Merge:** At the end of `configure-module` (and after handling any upstream `service-*-changed` event), run `push-sbom` to merge the base SBOMs with the live upstream `ns8:<uuid>` dependencies from `state/dependencies.json`.
- **Non-Blocking Delivery:** Push the merged CycloneDX JSON to `ns8-dependencytrack` (`PUT /api/v1/bom`) with a timeout of at most 10 seconds. The URL and API key come from `state/sbom.env`, the cluster-wide Redis hash `cluster/sbom_telemetry` (`url`, `api_key`), or a discovered `dependencytrack`/`http` service. Failure to reach Dependency-Track must log a warning and NEVER block module startup or configuration.
