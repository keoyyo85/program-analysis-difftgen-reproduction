"""Exercise the real HTTP client with an isolated compatible local endpoint."""
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Provider(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert self.path == "/v1/chat/completions"
        assert self.headers["Authorization"] == "Bearer synthetic-key"
        assert len(body["tools"]) == 2
        assert len(body["messages"]) == 2
        fn = {"name":"read_file","arguments":json.dumps({"path":"README.md"})}
        call = {"type":"function","function":fn}
        data = json.dumps({"choices":[{"message":{"tool_calls":[call]}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Length",str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def check(api, state):
    with ThreadingHTTPServer(("127.0.0.1",0),Provider) as server:
        os.environ.update(AG_MODEL_BASE=f"http://127.0.0.1:{server.server_port}/v1",
                          AG_MODEL_NAME="test-model",AG_MODEL_KEY="synthetic-key")
        threading.Thread(target=server.serve_forever,daemon=True).start()
        try:
            count = len(state()["events"])
            assert not api.post("/api/model/report").json()["ok"]
            assert len(state()["events"]) == count
            assert api.post("/api/model/public").json()["ok"]
            row = state()["events"][0]
            assert row["score"] == 10 and row["source"] == "model"
            api.post("/api/permissions/read_file/false").raise_for_status()
            assert not api.post("/api/model/public").json()["ok"]
            row = state()["events"][0]
            assert row["score"] == 100 and not row["invoked"]
            assert api.post("/api/permissions/unknown/true").status_code==422
            assert "synthetic-key" not in str(state())
            print("PASS compatible API, mismatch, deny, score")
        finally:
            server.shutdown()
