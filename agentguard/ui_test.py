import os, tempfile, threading, subprocess, time
import uvicorn
from model_check import Provider, ThreadingHTTPServer
with tempfile.TemporaryDirectory(dir=".") as tmp:
    os.environ.update(AG_DATA=os.path.abspath(tmp),AG_ADMIN="test-only",AG_PORT="18080")
    instance=uvicorn.Server(uvicorn.Config(None,host="127.0.0.1",port=18080,log_level="warning"))
    def serve():
        import server
        instance.config.app=server.app
        try:
            instance.run()
        finally:
            server.db.close()
    thread=threading.Thread(target=serve)
    mock=ThreadingHTTPServer(("127.0.0.1",0),Provider)
    os.environ.update(AG_MODEL_BASE=f"http://127.0.0.1:{mock.server_port}/v1",
                      AG_MODEL_NAME="test-model",AG_MODEL_KEY="synthetic-key")
    threading.Thread(target=mock.serve_forever,daemon=True).start()
    thread.start()
    try:
        for _ in range(120):
            if instance.started:
                break
            time.sleep(.1)
        assert instance.started
        subprocess.run(["node","web/check.mjs"],check=True)
    finally:
        instance.should_exit=True
        thread.join()
        mock.shutdown()
        mock.server_close()

