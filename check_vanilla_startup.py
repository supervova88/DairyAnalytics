"""Offline Windows launch check. Never loads the work profile or a provider key."""
import http.client
import json
import os
from pathlib import Path
import threading
import time

from vanilla_agent import framework_check
from vanilla_web import Server


def require(condition, stage):
    if not condition:
        raise RuntimeError(stage)


def check_web():
    # The real browser worker must take the missing-key path, even if the
    # caller happened to have a key in its environment.
    os.environ.pop("DEEPSEEK_API_KEY", None)
    with Server(0) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)

        def request(method, path, body=None, token=None):
            headers = {}
            if token is not None:
                headers["Authorization"] = "Bearer " + token
            if body is not None:
                headers["Content-Type"] = "application/json"
                headers["Origin"] = server.origin
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            return response.status, response.read()

        try:
            code, page = request("GET", "/")
            require(code == 200 and b"DairyAnalytics Vanilla" in page, "WEB_PAGE_FAILED")
            job = json.dumps({"question": "Offline launch check", "thread_id": "offline-smoke"})
            code, _ = request("POST", "/api/jobs", job, "wrong-token")
            require(code == 403, "WEB_AUTH_GUARD_FAILED")
            code, raw = request("POST", "/api/jobs", job, server.token)
            require(code == 202, "WEB_SUBMIT_FAILED")
            path = "/api/jobs/" + json.loads(raw)["job_id"]
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                code, raw = request("GET", path, token=server.token)
                require(code == 200, "WEB_POLL_FAILED")
                event = json.loads(raw)
                if event["status"] == "done":
                    result = event["result"]
                    require(result["status"] == "blocked" and "DeepSeek" in result["answer"],
                            "WEB_EXPECTED_NO_KEY_BLOCK")
                    return "ok"
                time.sleep(0.1)
            raise RuntimeError("WEB_JOB_TIMEOUT")
        finally:
            connection.close()
            server.stop_jobs()
            server.shutdown()
            thread.join(5)


def probe_existing_pacer_lock():
    """Only checks opening the existing lock; never creates or updates it."""
    path = Path.home() / "AppData" / "Local" / "DairyAnalytics" / "ugk-source-load-v1.lck"
    try:
        with path.open("r+b"):
            return "read_write_open_ok"
    except FileNotFoundError:
        return "not_initialized"
    except PermissionError:
        return "access_denied"
    except OSError:
        return "open_failed"


def main():
    report = {"mode": "offline", "pacer_lock_probe": probe_existing_pacer_lock()}
    failures = []
    for name, check in (("web", check_web), ("sdk", framework_check)):
        try:
            report[name] = check()
            if name == "sdk" and report[name].get("status") != "framework_ok":
                failures.append(name)
        except Exception as error:
            report[name] = {"status": "failed", "error": str(error) if type(error) is RuntimeError else type(error).__name__}
            failures.append(name)
    report["failed_checks"] = failures
    print(json.dumps(report, ensure_ascii=True), flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
