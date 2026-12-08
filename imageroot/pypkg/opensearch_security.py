#
# Copyright (C) 2026 Nethesis S.r.l.
# SPDX-License-Identifier: GPL-3.0-or-later
#

"""Minimal client for the OpenSearch Security REST API as the admin user.

The API listens on https with the demo certificates, only on the local
port published by the pod.
"""

import base64
import json
import os
import ssl
import time
import urllib.error
import urllib.request

import agent


def _context():
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


def _authorization():
    passwords = agent.read_envfile(os.path.join(os.environ["AGENT_STATE_DIR"], "passwords.env"))
    token = base64.b64encode(f"admin:{passwords['OPENSEARCH_INITIAL_ADMIN_PASSWORD']}".encode()).decode()
    return "Basic " + token


def request(method, path, body=None):
    """Call the API and return the decoded JSON answer."""
    payload = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        f"https://127.0.0.1:{os.environ['OPENSEARCH_PORT']}{path}",
        data=payload, method=method,
        headers={"Authorization": _authorization(), "Content-Type": "application/json"})
    with urllib.request.urlopen(req, context=_context(), timeout=30) as response:
        return json.loads(response.read() or b"{}")


def wait(timeout=180):
    """Wait until the API answers and the admin credentials are accepted."""
    deadline = time.time() + timeout
    while True:
        try:
            request("GET", "/_cluster/health")
            return
        except (urllib.error.URLError, ConnectionError, OSError):
            if time.time() > deadline:
                raise
            time.sleep(5)


def delete(path):
    """Delete a Security API resource; an already missing one is fine."""
    try:
        request("DELETE", path)
    except urllib.error.HTTPError as ex:
        if ex.code != 404:
            raise
