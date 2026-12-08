*** Settings ***
Library    SSHLibrary
Library    String

*** Variables ***
# Any resolvable-looking name: the schema demands a dot, nothing resolves it.
${TEST_HOST}    opensearch.ns8-ci.test

*** Test Cases ***
Check if opensearch is installed correctly
    ${output}  ${rc} =    Execute Command    add-module ${IMAGE_URL} 1
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0
    &{output} =    Evaluate    ${output}
    Set Suite Variable    ${module_id}    ${output.module_id}

Check if opensearch can be configured
    ${rc} =    Execute Command
    ...    api-cli run module/${module_id}/configure-module --data '{"host":"${TEST_HOST}","http2https":false,"lets_encrypt":false,"heap_mb":1024}'
    ...    return_rc=True  return_stdout=False
    Should Be Equal As Integers    ${rc}  0

Check if opensearch configuration reads back
    ${output}  ${rc} =    Execute Command    api-cli run module/${module_id}/get-configuration --data '{}'
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0
    ${config} =    Evaluate    json.loads('''${output}''')    modules=json
    Should Be Equal    ${config}[host]    ${TEST_HOST}
    Should Be Equal As Integers    ${config}[heap_mb]    1024

Check if opensearch dashboards works as expected
    ${rc} =    Execute Command    bash -c 'for i in $(seq 1 60); do curl -k -s -o /dev/null -f --resolve ${TEST_HOST}:443:127.0.0.1 https://${TEST_HOST}/ && exit 0; sleep 5; done; exit 1'
    ...    return_rc=True  return_stdout=False
    Should Be Equal As Integers    ${rc}  0

Check if the opensearch API is published to other modules
    ${output}  ${rc} =    Execute Command    redis-cli --no-auth-warning hget module/${module_id}/srv/tcp/opensearch port
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0
    Should Not Be Equal    ${output}    ${EMPTY}

Check if consumer credentials are scoped
    ${output}  ${rc} =    Execute Command
    ...    api-cli run module/${module_id}/register-consumer --data '{"consumer_module_id":"testconsumer","index_prefix":"testconsumer"}'
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0
    ${consumer} =    Evaluate    json.loads('''${output}''')    modules=json
    ${port} =    Execute Command    redis-cli --no-auth-warning hget module/${module_id}/srv/tcp/opensearch port
    ${port} =    Strip String    ${port}
    # Its own indexes are writable
    ${own} =    Execute Command    curl -k -s -o /dev/null -w '\\%{http_code}' -X PUT -H 'Content-Type: application/json' -d '{"a":1}' -u '${consumer}[username]:${consumer}[password]' https://127.0.0.1:${port}/testconsumer-files/_doc/1
    Should Be Equal    ${own}    201
    # Other indexes are not
    ${other} =    Execute Command    curl -k -s -o /dev/null -w '\\%{http_code}' -u '${consumer}[username]:${consumer}[password]' https://127.0.0.1:${port}/other-index
    Should Be Equal    ${other}    403
    ${members} =    Execute Command    redis-cli --no-auth-warning smembers module/${module_id}/dependents
    Should Contain    ${members}    testconsumer

Check if consumer credentials are removed
    ${rc} =    Execute Command
    ...    api-cli run module/${module_id}/unregister-consumer --data '{"consumer_module_id":"testconsumer"}'
    ...    return_rc=True  return_stdout=False
    Should Be Equal As Integers    ${rc}  0
    ${members} =    Execute Command    redis-cli --no-auth-warning smembers module/${module_id}/dependents
    Should Not Contain    ${members}    testconsumer

Check if the SBOM is generated without Dependency-Track
    # push-sbom must exit 0 even when no Dependency-Track is configured
    ${rc} =    Execute Command    runagent -m ${module_id} /home/${module_id}/.config/bin/push-sbom
    ...    return_rc=True  return_stdout=False
    Should Be Equal As Integers    ${rc}  0
    ${check} =    Execute Command    test -s /home/${module_id}/.config/state/sbom/live-sbom.json && echo present
    Should Contain    ${check}    present

Check if opensearch is removed correctly
    ${rc} =    Execute Command    remove-module --no-preserve ${module_id}
    ...    return_rc=True  return_stdout=False
    Should Be Equal As Integers    ${rc}  0
