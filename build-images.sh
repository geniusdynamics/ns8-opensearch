#!/bin/bash

#
# Copyright (C) 2023 Nethesis S.r.l.
# SPDX-License-Identifier: GPL-3.0-or-later
#

# Terminate on error
set -e

# Prepare variables for later use
images=()
# The image will be pushed to GitHub container registry
repobase="${REPOBASE:-ghcr.io/geniusdynamics}"
# Configure the image name
reponame="opensearch"
# Node.js 25+ no longer ships Corepack, install it from npm
# renovate: datasource=npm packageName=corepack
corepack_version=0.36.0
# renovate: datasource=docker packageName=docker.io/opensearchproject/opensearch
OPENSEARCH_VERSION=3.10.1
# renovate: datasource=docker packageName=docker.io/opensearchproject/opensearch-dashboards
# Keep 3.10.0: the upstream project has not published opensearch-dashboards 3.10.1
OPENSEARCH_DASHBOARDS_VERSION=3.10.0
# Create a new empty container image
container=$(buildah from scratch)

# Reuse existing nodebuilder-opensearch container, to speed up builds
if ! buildah containers --format "{{.ContainerName}}" | grep -q nodebuilder-opensearch; then
    echo "Pulling NodeJS runtime..."
    buildah from --name nodebuilder-opensearch -v "${PWD}:/usr/src:Z" docker.io/library/node:26.13.1-slim
    buildah run nodebuilder-opensearch sh -c "npm install -g corepack@${corepack_version} && corepack enable"
fi

echo "Build static UI files with node..."
buildah run \
    --workingdir=/usr/src/ui \
    --env="NODE_OPTIONS=--openssl-legacy-provider" \
    nodebuilder-opensearch \
    sh -c "yarn install && yarn build"

# Base SBOM of the runtime images: imageroot/bin/push-sbom merges it with the
# live NS8 dependency graph. syft and trivy are optional in the build
# environment; without them a metadata document still records the exact
# image references, so the module always embeds a valid CycloneDX file.
generate_base_sbom() {
    local name="$1" image="$2"
    local file="${PWD}/imageroot/etc/ns8-sbom/${name}.cdx.json"
    local repo="${image%:*}" tag="${image##*:}"
    if command -v syft >/dev/null 2>&1; then
        syft "${image}" -o cyclonedx-json > "${file}" || rm -f "${file}"
    elif command -v trivy >/dev/null 2>&1; then
        trivy image --quiet --format cyclonedx --output "${file}" "${image}" || rm -f "${file}"
    fi
    if [ ! -s "${file}" ]; then
        cat > "${file}" <<EOF
{
  "bomFormat": "CycloneDX",
  "specVersion": "1.5",
  "metadata": {
    "component": {
      "type": "container",
      "bom-ref": "pkg:docker/${repo#docker.io/}@${tag}",
      "name": "${repo#docker.io/}",
      "version": "${tag}"
    }
  },
  "components": [
    {
      "type": "container",
      "bom-ref": "pkg:docker/${repo#docker.io/}@${tag}",
      "name": "${repo#docker.io/}",
      "version": "${tag}"
    }
  ]
}
EOF
    fi
}

rm -rf "${PWD}/imageroot/etc/ns8-sbom"
mkdir -p "${PWD}/imageroot/etc/ns8-sbom"
generate_base_sbom opensearch "docker.io/opensearchproject/opensearch:${OPENSEARCH_VERSION}"
generate_base_sbom opensearch-dashboards "docker.io/opensearchproject/opensearch-dashboards:${OPENSEARCH_DASHBOARDS_VERSION}"

# Add imageroot directory to the container image
buildah add "${container}" imageroot /imageroot
buildah add "${container}" ui/dist /ui
# Setup the entrypoint, ask to reserve two TCP ports with the label and set a rootless container.
# The OpenSearch image runs the engine and the REST API, OpenSearch Dashboards serves
# the web UI: Traefik publishes only Dashboards, the API is a service for other modules.
# tcp-ports-demand=2: the first port is the OpenSearch REST API, the second is Dashboards.
buildah config --entrypoint=/ \
    --label="org.nethserver.authorizations=traefik@node:routeadm cluster:accountconsumer idp@any:clientadm keycloak@any:clientadm lemonldapng@any:clientadm" \
    --label="org.nethserver.tcp-ports-demand=2" \
    --label="org.nethserver.rootfull=0" \
    --label="org.nethserver.min-core=3.20.1" \
    --label="org.nethserver.images=docker.io/opensearchproject/opensearch:${OPENSEARCH_VERSION} docker.io/opensearchproject/opensearch-dashboards:${OPENSEARCH_DASHBOARDS_VERSION}" \
    "${container}"
# Commit the image
buildah commit "${container}" "${repobase}/${reponame}"

# Append the image URL to the images array
images+=("${repobase}/${reponame}")

#
# NOTICE:
#
# It is possible to build and publish multiple images.
#
# 1. create another buildah container
# 2. add things to it and commit it
# 3. append the image url to the images array
#

#
# Setup CI when pushing to Github.
# Warning! docker::// protocol expects lowercase letters (,,)
if [[ -n "${CI}" ]]; then
    # Set output value for Github Actions
    printf "images=%s\n" "${images[*],,}" >> "${GITHUB_OUTPUT}"
else
    # Just print info for manual push
    printf "Publish the images with:\n\n"
    for image in "${images[@],,}"; do printf "  buildah push %s docker://%s:%s\n" "${image}" "${image}" "${IMAGETAG:-latest}" ; done
    printf "\n"
fi
