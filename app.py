import asyncio
import atexit
import ctypes
from datetime import datetime
import json
import os
from pathlib import Path
import socket
import sys
import threading
from typing import Optional
from werkzeug.serving import ThreadedWSGIServer

from flask import Flask, Response, jsonify, request, send_from_directory, stream_with_context

from bot import (
    BotCallbacks,
    BotConfig,
    DEFAULT_CONFIG,
    DEFAULT_ROOM,
    EXAM_OPTIONS,
    ROOM_OPTIONS,
    build_bot_config,
    format_time_range,
    format_time_range_candidates,
    parse_and_format_date,
    run_bot_async,
)

BASE_DIR = Path(__file__).resolve().parent
MAX_LOGS = 500
SERVER_PID = os.getpid()
SERVER_STARTED_AT = datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _compute_build_stamp() -> str:
    app_mtime = datetime.fromtimestamp(Path(__file__).stat().st_mtime).strftime(
        "%Y%m%d-%H%M%S"
    )
    bot_path = BASE_DIR / "bot.py"
    bot_mtime = (
        datetime.fromtimestamp(bot_path.stat().st_mtime).strftime("%Y%m%d-%H%M%S")
        if bot_path.exists()
        else "unknown"
    )
    return f"app:{app_mtime}|bot:{bot_mtime}|pid:{SERVER_PID}"


SERVER_BUILD_ID = _compute_build_stamp()


def _detect_desktop_context() -> tuple[Optional[str], bool]:
    """
    Return (desktop_name, is_non_interactive) on Windows.

    Playwright launches Chrome on the active thread desktop. If app.py runs inside
    an isolated background desktop (such as 'exebox-...'), Chrome windows open
    hidden from the user's interactive 'Default' desktop.
    """
    if os.name != "nt":
        return None, False
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        uoi_name = 2
        desk_handle = user32.GetThreadDesktop(kernel32.GetCurrentThreadId())
        if not desk_handle:
            return None, False
        buf = ctypes.create_unicode_buffer(256)
        needed = ctypes.c_uint32(0)
        ok = user32.GetUserObjectInformationW(
            desk_handle,
            uoi_name,
            buf,
            ctypes.sizeof(buf),
            ctypes.byref(needed),
        )
        if not ok:
            return None, False
        desktop_name = (buf.value or "").strip()
        if not desktop_name:
            return None, False
        return desktop_name, desktop_name.lower() != "default"
    except Exception:
        return None, False


class BotController:
    """Thread-safe singleton coordinator bridging Flask and Playwright bot.py."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._state_version = 0

        self._active = False
        self._phase = "idle"
        self._browser_open = False
        self._thread: Optional[threading.Thread] = None

        self._stop_event = threading.Event()
        self._login_confirmed_event = threading.Event()
        self._close_browser_event = threading.Event()

        self._selected_exam = DEFAULT_CONFIG["exam_name"]
        self._selected_date_raw = DEFAULT_CONFIG["exam_date"]
        formatted_date, _ = parse_and_format_date(DEFAULT_CONFIG["exam_date"])
        self._selected_date = formatted_date
        self._selected_time = format_time_range(
            DEFAULT_CONFIG["start_time"], DEFAULT_CONFIG["end_time"]
        )
        self._selected_room = DEFAULT_CONFIG["room_number"]
        self._purpose = DEFAULT_CONFIG["purpose"]
        self._checking_interval = float(DEFAULT_CONFIG["checking_interval"])

        self._checks_performed = 0
        self._current_activity = "Idle"
        self._booking_result = "Not Started"
        self._last_error: Optional[str] = None

        self._logs: list[dict] = []
        self._next_log_id = 1
        self._shutdown_requested = False

    def _notify_locked(self) -> None:
        self._state_version += 1
        self._cond.notify_all()

    def _append_log_locked(self, message: str, level: str = "info") -> None:
        timestamp = datetime.now().strftime("%H:%M:%S")
        entry = {
            "id": self._next_log_id,
            "timestamp": timestamp,
            "level": level,
            "message": message,
        }
        self._next_log_id += 1
        self._logs.append(entry)
        if len(self._logs) > MAX_LOGS:
            self._logs = self._logs[-MAX_LOGS:]
        print(f"[{timestamp}] [{level.upper()}] {message}", flush=True)
        self._notify_locked()

    def add_log(self, message: str, level: str = "info") -> None:
        with self._lock:
            self._append_log_locked(message, level)

    def update_status(
        self,
        phase: Optional[str] = None,
        activity: Optional[str] = None,
        checks: Optional[int] = None,
        booking_result: Optional[str] = None,
        browser_open: Optional[bool] = None,
        error: Optional[str] = None,
    ) -> None:
        with self._lock:
            if phase is not None:
                self._phase = phase
                if phase in ("completed", "stopped", "error", "idle"):
                    self._active = False
            if activity is not None:
                self._current_activity = activity
            if checks is not None:
                self._checks_performed = checks
            if booking_result is not None:
                self._booking_result = booking_result
            if browser_open is not None:
                self._browser_open = browser_open
            if error is not None:
                self._last_error = error
            self._notify_locked()

    def get_snapshot(self, since_log_id: int = 0) -> dict:
        with self._lock:
            return self._build_snapshot_locked(since_log_id)

    def _build_snapshot_locked(self, since_log_id: int = 0) -> dict:
        logs = [entry for entry in self._logs if entry["id"] > since_log_id]
        last_log_id = self._logs[-1]["id"] if self._logs else since_log_id
        is_running = self._active and self._phase in (
            "starting",
            "waiting_login",
            "monitoring",
            "stopping",
        )
        desktop_name, non_interactive_desktop = _detect_desktop_context()
        return {
            "bot_status": "Running" if is_running else "Stopped",
            "is_running": is_running,
            "waiting_for_login": bool(self._active and self._phase == "waiting_login"),
            "monitoring_active": bool(self._active and self._phase == "monitoring"),
            "phase": self._phase,
            "browser_open": self._browser_open,
            "selected_exam": self._selected_exam,
            "selected_date": self._selected_date,
            "selected_date_raw": self._selected_date_raw,
            "selected_time": self._selected_time,
            "selected_room": self._selected_room,
            "purpose": self._purpose,
            "checking_interval": self._checking_interval,
            "check_interval": self._checking_interval,
            "checks_performed": self._checks_performed,
            "current_activity": self._current_activity,
            "booking_result": self._booking_result,
            "last_error": self._last_error,
            "server_pid": SERVER_PID,
            "server_started_at": SERVER_STARTED_AT,
            "server_build": SERVER_BUILD_ID,
            "desktop_name": desktop_name,
            "non_interactive_desktop": non_interactive_desktop,
            "logs": logs,
            "last_log_id": last_log_id,
            "version": self._state_version,
        }

    def start_bot(self, payload: dict) -> tuple[bool, str, int, dict]:
        config = build_bot_config(payload)

        previous_thread: Optional[threading.Thread] = None
        with self._lock:
            if self._active or self._phase in (
                "starting",
                "waiting_login",
                "monitoring",
                "stopping",
            ):
                return (
                    False,
                    "Bot is already running. Stop the current session before starting another.",
                    409,
                    self._build_snapshot_locked(),
                )

            if self._thread is not None and self._thread.is_alive():
                # Previous completed run still keeping Chrome open; signal it to close first
                self._close_browser_event.set()
                previous_thread = self._thread

        if previous_thread is not None:
            previous_thread.join(timeout=5.0)

        with self._lock:
            if self._active:
                return (
                    False,
                    "Bot is already running.",
                    409,
                    self._build_snapshot_locked(),
                )

            self._stop_event = threading.Event()
            self._login_confirmed_event = threading.Event()
            self._close_browser_event = threading.Event()

            self._active = True
            self._phase = "starting"
            self._browser_open = False

            self._selected_exam = config.exam_name
            self._selected_date_raw = config.exam_date_raw
            self._selected_date = config.target_date
            self._selected_time = config.target_times[0]
            self._selected_room = config.room_number
            self._purpose = config.purpose
            self._checking_interval = config.checking_interval

            self._checks_performed = 0
            self._current_activity = "Opening Chrome browser..."
            self._booking_result = "In Progress"
            self._last_error = None

            self._append_log_locked(
                f"Starting bot for {config.exam_name} on "
                f"{config.target_date} ({config.target_times[0]}) | "
                f"Room: {config.room_number}.",
                "info",
            )
            desktop_name, non_interactive_desktop = _detect_desktop_context()
            if non_interactive_desktop:
                self._append_log_locked(
                    f"Server is running on non-interactive desktop '{desktop_name}'. "
                    "Chrome window may be hidden — restart "
                    "'.venv\\Scripts\\python.exe app.py' from your own terminal.",
                    "warning",
                )

            worker = threading.Thread(
                target=self._run_worker,
                args=(
                    config,
                    self._stop_event,
                    self._login_confirmed_event,
                    self._close_browser_event,
                ),
                name="cia-bot-worker",
                daemon=True,
            )
            snapshot = self._build_snapshot_locked()
            if snapshot.get("selected_room") != config.room_number:
                self._stop_event.set()
                self._active = False
                self._phase = "error"
                raise ValueError(
                    "Internal room state mismatch: snapshot selected_room does not match config."
                )

            self._thread = worker
            worker.start()
            return True, "Bot started.", 200, snapshot

    def _run_worker(
        self,
        config: BotConfig,
        stop_event: threading.Event,
        login_confirmed_event: threading.Event,
        close_browser_event: threading.Event,
    ) -> None:
        callbacks = BotCallbacks(
            on_log=self.add_log,
            on_status=self.update_status,
        )
        try:
            asyncio.run(
                run_bot_async(
                    config,
                    callbacks,
                    stop_event,
                    login_confirmed_event,
                    close_browser_event,
                )
            )
        except Exception as exc:
            self.add_log(f"Error occurred: {exc}", "error")
            self.update_status(
                phase="error",
                activity="Error occurred",
                booking_result="Automation error.",
                error=str(exc),
            )
        finally:
            with self._lock:
                self._active = False
                self._browser_open = False
                if self._phase in ("starting", "waiting_login", "monitoring", "stopping"):
                    self._phase = "stopped"
                    if self._current_activity not in ("Idle", "Stopped by user", "Browser closed"):
                        self._current_activity = "Stopped"
                self._notify_locked()

    def stop_bot(self) -> tuple[bool, str, int, dict]:
        with self._lock:
            if not self._active:
                return (
                    False,
                    "Bot is already stopped.",
                    200,
                    self._build_snapshot_locked(),
                )
            self._stop_event.set()
            self._close_browser_event.set()
            self._phase = "stopping"
            self._current_activity = "Stopping bot safely..."
            self._append_log_locked("Stop requested. Closing monitoring safely...", "warning")
            return True, "Stopping bot...", 200, self._build_snapshot_locked()

    def confirm_login(self) -> tuple[bool, str, int, dict]:
        with self._lock:
            if not self._active or self._phase != "waiting_login":
                return (
                    False,
                    "Bot is not waiting for login.",
                    400,
                    self._build_snapshot_locked(),
                )
            self._login_confirmed_event.set()
            self._append_log_locked("Manual login confirmed from controller.", "info")
            return (
                True,
                "Login confirmed. Starting monitoring...",
                200,
                self._build_snapshot_locked(),
            )

    def close_browser(self) -> tuple[bool, str, int, dict]:
        with self._lock:
            if self._active:
                return (
                    False,
                    "Stop the bot to close an active session.",
                    409,
                    self._build_snapshot_locked(),
                )
            if not self._browser_open:
                return (
                    False,
                    "No open browser session to close.",
                    200,
                    self._build_snapshot_locked(),
                )
            self._close_browser_event.set()
            self._append_log_locked("Closing completed browser session...", "info")
            return True, "Closing browser session.", 200, self._build_snapshot_locked()

    def reset_configuration(self) -> tuple[bool, str, int, dict]:
        with self._lock:
            if self._active:
                return (
                    False,
                    "Stop the bot before resetting configuration.",
                    409,
                    self._build_snapshot_locked(),
                )

            self._selected_exam = DEFAULT_CONFIG["exam_name"]
            self._selected_date_raw = DEFAULT_CONFIG["exam_date"]
            formatted_date, _ = parse_and_format_date(DEFAULT_CONFIG["exam_date"])
            self._selected_date = formatted_date
            self._selected_time = format_time_range(
                DEFAULT_CONFIG["start_time"], DEFAULT_CONFIG["end_time"]
            )
            self._selected_room = DEFAULT_CONFIG["room_number"]
            self._purpose = DEFAULT_CONFIG["purpose"]
            self._checking_interval = float(DEFAULT_CONFIG["checking_interval"])

            self._checks_performed = 0
            self._phase = "idle"
            self._current_activity = "Idle"
            self._booking_result = "Not Started"
            self._last_error = None
            self._append_log_locked("Configuration reset to default values.", "info")
            return True, "Configuration reset.", 200, self._build_snapshot_locked()

    def clear_logs(self) -> dict:
        with self._lock:
            self._logs = []
            self._notify_locked()
            return self._build_snapshot_locked(self._next_log_id - 1)

    def wait_for_update(self, last_version: int, timeout: float = 1.5) -> tuple[int, bool]:
        with self._cond:
            if self._shutdown_requested:
                return self._state_version, True
            if self._state_version == last_version:
                self._cond.wait(timeout=timeout)
            return self._state_version, self._shutdown_requested

    def shutdown(self) -> None:
        with self._lock:
            self._shutdown_requested = True
            self._stop_event.set()
            self._close_browser_event.set()
            self._notify_locked()


controller = BotController()
atexit.register(controller.shutdown)

app = Flask(__name__)


@app.route("/")
def index():
    return send_from_directory(BASE_DIR, "index.html")


@app.route("/css/<path:filename>")
def serve_css(filename: str):
    return send_from_directory(BASE_DIR / "css", filename)


@app.route("/js/<path:filename>")
def serve_js(filename: str):
    return send_from_directory(BASE_DIR / "js", filename)


@app.route("/api/defaults", methods=["GET"])
def api_defaults():
    formatted_date, _ = parse_and_format_date(DEFAULT_CONFIG["exam_date"])
    formatted_time = format_time_range(
        DEFAULT_CONFIG["start_time"], DEFAULT_CONFIG["end_time"]
    )
    time_candidates = format_time_range_candidates(
        DEFAULT_CONFIG["start_time"], DEFAULT_CONFIG["end_time"]
    )
    desktop_name, non_interactive_desktop = _detect_desktop_context()
    return jsonify(
        {
            "defaults": DEFAULT_CONFIG,
            "exam_options": list(EXAM_OPTIONS),
            "room_options": [DEFAULT_ROOM, *ROOM_OPTIONS],
            "formatted_date": formatted_date,
            "formatted_time": formatted_time,
            "time_candidates": time_candidates,
            "server_pid": SERVER_PID,
            "server_started_at": SERVER_STARTED_AT,
            "server_build": SERVER_BUILD_ID,
            "desktop_name": desktop_name,
            "non_interactive_desktop": non_interactive_desktop,
        }
    )


@app.route("/api/preview-format", methods=["POST"])
def api_preview_format():
    data = request.get_json(silent=True) or {}
    result = {
        "valid": True,
        "formatted_date": "",
        "formatted_time": "",
        "time_candidates": [],
        "errors": {},
    }

    try:
        formatted_date, _ = parse_and_format_date(str(data.get("exam_date", "")))
        result["formatted_date"] = formatted_date
    except ValueError as exc:
        result["valid"] = False
        result["errors"]["exam_date"] = str(exc)

    try:
        start_val = str(data.get("start_time", ""))
        end_val = str(data.get("end_time", ""))
        result["formatted_time"] = format_time_range(start_val, end_val)
        result["time_candidates"] = format_time_range_candidates(start_val, end_val)
    except ValueError as exc:
        result["valid"] = False
        result["errors"]["time"] = str(exc)

    return jsonify(result)


@app.route("/api/status", methods=["GET"])
def api_status():
    since_raw = request.args.get("since", "0")
    try:
        since_id = max(0, int(since_raw))
    except ValueError:
        since_id = 0
    return jsonify(controller.get_snapshot(since_log_id=since_id))


@app.route("/api/logs", methods=["GET"])
def api_logs():
    since_raw = request.args.get("since", "0")
    try:
        since_id = max(0, int(since_raw))
    except ValueError:
        since_id = 0
    snapshot = controller.get_snapshot(since_log_id=since_id)
    return jsonify(
        {
            "ok": True,
            "logs": snapshot["logs"],
            "last_log_id": snapshot["last_log_id"],
        }
    )


@app.route("/api/start", methods=["POST"])
def api_start():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"ok": False, "error": "Invalid JSON configuration payload."}), 400

    try:
        ok, message, status_code, snapshot = controller.start_bot(payload)
    except ValueError as exc:
        return (
            jsonify(
                {
                    "ok": False,
                    "error": str(exc),
                    "status": controller.get_snapshot(),
                }
            ),
            400,
        )

    resp = {"ok": ok, "message": message, "status": snapshot}
    if not ok:
        resp["error"] = message
    return jsonify(resp), status_code


def _action_response(ok: bool, message: str, status_code: int, snapshot: dict):
    resp = {"ok": ok, "message": message, "status": snapshot}
    if not ok and status_code >= 400:
        resp["error"] = message
    return jsonify(resp), status_code


@app.route("/api/stop", methods=["POST"])
def api_stop():
    ok, message, status_code, snapshot = controller.stop_bot()
    return _action_response(ok, message, status_code, snapshot)


@app.route("/api/confirm-login", methods=["POST"])
def api_confirm_login():
    ok, message, status_code, snapshot = controller.confirm_login()
    return _action_response(ok, message, status_code, snapshot)


@app.route("/api/close-browser", methods=["POST"])
def api_close_browser():
    ok, message, status_code, snapshot = controller.close_browser()
    return _action_response(ok, message, status_code, snapshot)


@app.route("/api/reset", methods=["POST"])
def api_reset():
    ok, message, status_code, snapshot = controller.reset_configuration()
    return _action_response(ok, message, status_code, snapshot)


@app.route("/api/clear-logs", methods=["POST"])
def api_clear_logs():
    snapshot = controller.clear_logs()
    return jsonify({"ok": True, "status": snapshot}), 200


@app.route("/api/stream", methods=["GET"])
def api_stream():
    since_raw = request.args.get("since", "0")
    try:
        last_log_id = max(0, int(since_raw))
    except ValueError:
        last_log_id = 0

    def event_stream():
        nonlocal last_log_id
        initial = controller.get_snapshot(since_log_id=last_log_id)
        last_version = initial["version"]
        last_log_id = initial["last_log_id"]
        yield f"event: state\ndata: {json.dumps(initial)}\n\n"

        while True:
            new_version, shutting_down = controller.wait_for_update(
                last_version, timeout=1.5
            )
            if shutting_down:
                break
            if new_version != last_version:
                snapshot = controller.get_snapshot(since_log_id=last_log_id)
                last_version = snapshot["version"]
                last_log_id = snapshot["last_log_id"]
                yield f"event: state\ndata: {json.dumps(snapshot)}\n\n"
            else:
                yield ": keepalive\n\n"

    headers = {
        "Cache-Control": "no-cache",
        "Connection": "keep-alive",
        "X-Accel-Buffering": "no",
    }
    return Response(
        stream_with_context(event_stream()),
        mimetype="text/event-stream",
        headers=headers,
    )


class _ExclusiveWSGIServer(ThreadedWSGIServer):
    """Single-instance HTTP server that rejects silent port sharing on Windows."""

    allow_reuse_address = False

    def server_bind(self) -> None:
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            try:
                self.socket.setsockopt(
                    socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1
                )
            except OSError:
                pass
        super().server_bind()


def _ensure_port_available(host: str, port: int) -> None:
    """
    Fail fast if another process is already listening on (host, port) so
    Windows SO_REUSEADDR never silently routes traffic to a stale app.py.
    """
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.settimeout(0.4)
    try:
        if probe.connect_ex((host, port)) == 0:
            raise RuntimeError(
                f"Port {port} on {host} is already in use by another running process. "
                "Stop the existing python app.py instance before starting a new one."
            )
    finally:
        probe.close()

    bind_probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            bind_probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        bind_probe.bind((host, port))
    except OSError as exc:
        raise RuntimeError(
            f"Port {port} on {host} is already bound ({exc}). "
            "Stop any existing CIA BOT CONTROLLER server and try again."
        ) from exc
    finally:
        bind_probe.close()


def run_single_instance_server(host: str = "127.0.0.1", port: int = 5000) -> None:
    """Start the Flask server exclusively on (host, port) with build telemetry."""
    _ensure_port_available(host, port)
    server = _ExclusiveWSGIServer(host, port, app)
    controller.add_log(
        f"Server ready on http://{host}:{port} | {SERVER_BUILD_ID} | "
        f"started {SERVER_STARTED_AT}",
        "info",
    )
    desktop_name, non_interactive_desktop = _detect_desktop_context()
    if non_interactive_desktop:
        controller.add_log(
            f"Non-interactive Windows desktop detected ({desktop_name}). "
            "Chrome launched from this server may be hidden — start "
            "'.venv\\Scripts\\python.exe app.py' from your visible terminal instead.",
            "warning",
        )
    try:
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == "__main__":
    try:
        run_single_instance_server("127.0.0.1", 5000)
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr, flush=True)
        sys.exit(1)
