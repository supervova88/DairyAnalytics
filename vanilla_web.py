"""Local browser shell. Run with python vanilla_web.py."""
import argparse
import errno
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

BASE = Path(__file__).resolve().parent
LIMIT = 16_384
TIMEOUT = 600


def run_job(server, job, question, thread_id):
    proc = None
    outcome = {"status": "error", "answer": "Агент не завершил запрос."}
    try:
        with server.guard:
            if job["cancel"]:
                return
            proc = subprocess.Popen(
                [sys.executable, "-u", str(BASE / "vanilla_agent.py"), "--json"],
                cwd=BASE, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, encoding="utf-8", errors="replace",
                env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            job["process"] = proc
        raw, _ = proc.communicate(json.dumps({"question": question, "thread_id": thread_id},
                                             ensure_ascii=False), timeout=TIMEOUT)
        if proc.returncode == 0:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                outcome = parsed
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        outcome = {"status": "error", "answer": "Истекло время ожидания агента."}
    except (OSError, ValueError):
        pass
    finally:
        with server.guard:
            if job["cancel"]:
                outcome = {"status": "cancelled", "answer": "Запрос отменён."}
            job.update(process=None, result=outcome, ended=time.monotonic())


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port):
        self.token = secrets.token_urlsafe(32)
        self.guard = threading.Lock()
        self.jobs = {}
        super().__init__(("127.0.0.1", port), Handler)
        self.host = f"127.0.0.1:{self.server_port}"
        self.origin = f"http://{self.host}"

    def stop_jobs(self):
        with self.guard:
            for job in self.jobs.values():
                if job["result"] is None:
                    job["cancel"] = True
                    if job["process"] is not None:
                        try:
                            job["process"].kill()
                        except OSError:
                            pass


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, status, value, kind="application/json; charset=utf-8"):
        payload = (json.dumps(value, ensure_ascii=False).encode("utf-8")
                   if not isinstance(value, bytes) else value)
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                         "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        try:
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def origin_ok(self):
        return (self.client_address[0] == "127.0.0.1" and self.headers.get("Host") == self.server.host
                and self.headers.get("Origin", self.server.origin) == self.server.origin)

    def authorized(self):
        header = self.headers.get("Authorization", "")
        return self.origin_ok() and hmac.compare_digest(
            header.encode("utf-8"), f"Bearer {self.server.token}".encode("ascii"))

    def do_GET(self):
        if not self.origin_ok():
            return self.reply(403, {"error": "Доступ разрешён только с этого компьютера."})
        if urlsplit(self.path).path == "/":
            return self.reply(200, (BASE / "vanilla_ui.html").read_bytes(), "text/html; charset=utf-8")
        match = re.fullmatch(r"/api/jobs/([a-f0-9]{32})", self.path)
        if not match:
            return self.reply(404, {"error": "Страница не найдена."})
        if not self.authorized():
            return self.reply(403, {"error": "Откройте ссылку из окна запуска."})
        with self.server.guard:
            job = self.server.jobs.get(match[1])
            if not job:
                return self.reply(404, {"error": "Запрос не найден."})
            record = {"status": ("done" if job["result"] is not None else
                                 ("cancelling" if job["cancel"] else "running")),
                      "elapsed": round((job["ended"] or time.monotonic()) - job["started"], 2),
                      "result": job["result"]}
        self.reply(200, record)

    def do_POST(self):
        if not self.authorized():
            return self.reply(403, {"error": "Откройте ссылку из окна запуска."})
        cancel = re.fullmatch(r"/api/jobs/([a-f0-9]{32})/cancel", self.path)
        if cancel:
            with self.server.guard:
                job = self.server.jobs.get(cancel[1])
                if not job:
                    return self.reply(404, {"error": "Запрос не найден."})
                if job["result"] is None:
                    job["cancel"] = True
                    if job["process"] is not None:
                        try:
                            job["process"].kill()
                        except OSError:
                            pass
            return self.reply(202, {"status": "cancelling"})
        if self.path != "/api/jobs":
            return self.reply(404, {"error": "Страница не найдена."})
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= LIMIT or self.headers.get_content_type() != "application/json":
                raise ValueError
            self.connection.settimeout(5)
            data = json.loads(self.rfile.read(size))
            question, thread_id = data["question"], data["thread_id"]
            if (not isinstance(question, str) or not question.strip() or len(question) > 4000
                    or not isinstance(thread_id, str)
                    or not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", thread_id)):
                raise ValueError
        except (ValueError, KeyError, TypeError, OSError):
            return self.reply(400, {"error": "Некорректный запрос."})
        with self.server.guard:
            jobs = self.server.jobs
            if any(j["result"] is None for j in jobs.values()):
                return self.reply(409, {"error": "Уже выполняется запрос. Дождитесь ответа или отмените его."})
            while len(jobs) >= 20:
                del jobs[next(iter(jobs))]
            job_id = secrets.token_hex(16)
            job = {"started": time.monotonic(), "ended": None, "result": None,
                   "cancel": False, "process": None}
            jobs[job_id] = job
        threading.Thread(target=run_job, args=(self.server, job, question.strip(), thread_id),
                         daemon=True).start()
        self.reply(202, {"job_id": job_id})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8767)
    parser.add_argument("--open", action="store_true", help="Open the browser automatically.")
    options = parser.parse_args()
    try:
        server = Server(options.port)
    except OSError as error:
        if not options.open or (error.errno != errno.EADDRINUSE and getattr(error, "winerror", None) != 10048):
            raise
        server = Server(0)
    with server:
        url = f"{server.origin}/?token={server.token}"
        print(f"Откройте эту ссылку на этом компьютере: {url}", flush=True)
        if options.open:
            import webbrowser
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.stop_jobs()


if __name__ == "__main__":
    main()

