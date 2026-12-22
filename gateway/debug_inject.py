"""Debug inject: call _agent_list and _agent_use directly, extracting runner from live gateway."""
import socket, json, os, subprocess, tempfile, time

# Control socket uses JSON lines
sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
sock.settimeout(10)
sock.connect("/root/.hermes/gateway.sock")

# Write debug inject request
inj = json.dumps({
    "command": "run",
    "inject": json.dumps({
        "inject_id": "debug-agent-list",
        "python_code": '''
import os, json
from hermes_cli.profiles import list_profiles, profile_exists, normalize_profile_name, read_profile_meta
profiles = list_profiles()
result = {"count": len(profiles), "names": [p.name for p in profiles]}
# Also test agent_use code path
target = normalize_profile_name("xcx")
result["xcx_exists"] = profile_exists(target)
result["xcx_normalized"] = target
print("DEBUG-INJECT:", json.dumps(result))
''',
        "component": "gateway"
    })
})
print("REQ:", inj[:200])
sock.sendall((inj + "\n").encode())
time.sleep(2)
resp = b""
while True:
    try:
        chunk = sock.recv(4096)
        if not chunk:
            break
        resp += chunk
    except TimeoutError:
        break
print("RESP:", resp.decode(errors='replace')[:500])
sock.close()
