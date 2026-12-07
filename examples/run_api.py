"""Run the offline graph through a running ComfyUI server."""

import argparse
import json
import sys
import time
import uuid
from pathlib import Path

import httpx
import websocket


def run(server, variant, timeout):
    graph = json.loads(
        (Path(__file__).resolve().parents[1] / "workflows/code_review_api.json").read_text(
            encoding="utf8"
        )
    )
    graph["1"]["inputs"]["repository"] = variant
    client_id = uuid.uuid4().hex
    deadline = time.monotonic() + timeout
    with httpx.Client(base_url=server.rstrip("/"), timeout=15) as client:
        ws = websocket.create_connection(
            server.rstrip("/").replace("http", "ws", 1) + "/ws?clientId=" + client_id, timeout=5
        )
        try:
            reply = client.post("/prompt", json={"prompt": graph, "client_id": client_id})
            reply.raise_for_status()
            pid = reply.json()["prompt_id"]
            while time.monotonic() < deadline:
                try:
                    event = ws.recv()
                    if isinstance(event, bytes):
                        continue
                    event = json.loads(event)
                    if event.get("data", {}).get("prompt_id") != pid:
                        continue
                    if event["type"] in ("execution_error", "execution_interrupted"):
                        raise RuntimeError("Review failed: " + pid)
                    if event["type"] not in ("execution_success", "executing"):
                        continue
                except websocket.WebSocketTimeoutException:
                    pass
                result = client.get("/history/" + pid).raise_for_status().json().get(pid)
                if not result:
                    continue
                if result["status"]["status_str"] == "error":
                    raise RuntimeError("Review failed: " + pid)
                for output in result["outputs"].values():
                    if "report" in output:
                        return json.loads(output["report"][0])
                raise RuntimeError("Missing dashboard output")
            raise TimeoutError(pid)
        finally:
            ws.close()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("--server", default="http://127.0.0.1:8188")
    parser.add_argument("--variant", choices=["broken", "fixed"], default="broken")
    parser.add_argument("--timeout", type=int, default=300)
    args = parser.parse_args()
    print(json.dumps(run(args.server, args.variant, args.timeout), ensure_ascii=False, indent=2))
