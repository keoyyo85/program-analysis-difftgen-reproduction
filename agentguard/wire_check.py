"""Windows loopback verification. Only frame numbers and endpoint paths are emitted."""
import subprocess
import sys
import time
from pathlib import Path

tshark = Path(r"C:\Program Files\Wireshark\tshark.exe")
cmd = [str(tshark.with_name("dumpcap.exe")), "-i", r"\Device\NPF_Loopback",
       "-f", "ip and src host 127.0.0.1 and dst host 127.0.0.1 and tcp dst port 18080",
       "-a", "duration:15", "-w", "-"]
with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as capture:
    while True:
        line = capture.stderr.readline()
        if not line:
            raise RuntimeError("Capture unavailable")
        if b"File:" in line:
            break
    run = subprocess.run([sys.executable, "integration.py"], check=False)
    raw = capture.communicate(timeout=20)[0]
    if run.returncode or capture.returncode:
        raise RuntimeError("Test or capture failed")
    parsed = subprocess.run([str(tshark), "-n", "-r", "-", "-d", "tcp.port==18080,http",
        "-Y", 'http.request.method == "POST" && tcp contains "tools/call" && (http.request.uri == "/gateway/mcp" || http.request.uri == "/lab/mcp")',
        "-T", "fields", "-e", "frame.number", "-e", "http.request.uri"],
        input=raw, stdout=subprocess.PIPE, check=True)
    del raw
    lines = parsed.stdout.decode().splitlines()
    routes = [line.split()[-1] for line in lines]
    print(*lines, sep="\n")
    # First eight sequential invocations, then two concurrent ones and one blocked write.
    g, w = "/gateway/mcp", "/lab/mcp"
    expected = [g,w,g,g,g,g,w,g,g,g,g,g,w,g]
    if routes != expected:
        raise AssertionError(f"Unexpected call sequence: {routes}")
    print("PASS 11 gateway calls, 3 forwarded")
