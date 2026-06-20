from __future__ import annotations

import json
import os
import re
import signal
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Protocol


@dataclass(frozen=True)
class ProcessResult:
    returncode: int
    stdout: str = ""
    stderr: str = ""


class ProcessHandle(Protocol):
    pid: int

    def poll(self) -> int | None:
        ...


Runner = Callable[[list[str], float], ProcessResult]
PopenFactory = Callable[..., ProcessHandle]


PTZ_CONTROLS = {
    "pan": "pan_absolute",
    "tilt": "tilt_absolute",
    "zoom": "zoom_absolute",
    "focus": "focus_absolute",
}


class CameraController:
    """Small public interface for capture, recording, movement, and analysis."""

    def __init__(
        self,
        *,
        photo_dir: Path | None = None,
        video_dir: Path | None = None,
        state_dir: Path | None = None,
        device_lister: Callable[[], list[str]] | None = None,
        which: Callable[[str], str | None] | None = None,
        runner: Runner | None = None,
        popen: PopenFactory | None = None,
        sleep: Callable[[float], None] | None = None,
        pid_alive: Callable[[int], bool] | None = None,
        startup_probe_seconds: float = 0.2,
    ) -> None:
        self.photo_dir = photo_dir or Path.home() / "Pictures" / "Camera"
        self.video_dir = video_dir or Path.home() / "Videos" / "Camera"
        self.state_dir = state_dir or Path.home() / ".hermes" / "workspace" / "camera"
        self.device_lister = device_lister or self._default_device_lister
        self.which = which or shutil.which
        self.runner = runner or self._default_runner
        self.popen = popen or subprocess.Popen
        self.sleep = sleep or time.sleep
        self.pid_alive = pid_alive or self._default_pid_alive
        self.startup_probe_seconds = startup_probe_seconds

    @property
    def recording_state_path(self) -> Path:
        return self.state_dir / "recording.json"

    def status(self, args: dict[str, Any] | None = None) -> dict[str, Any]:
        args = args or {}
        devices = self.device_lister()
        device = self._resolve_device(args.get("device"))
        payload: dict[str, Any] = {
            "success": True,
            "devices": devices,
            "selected_device": device,
            "tools": {
                "ffmpeg": self.which("ffmpeg"),
                "ffprobe": self.which("ffprobe"),
                "v4l2-ctl": self.which("v4l2-ctl"),
                "agy": self.which("agy"),
                "lsusb": self.which("lsusb"),
            },
            "recording": self.recording_state(),
            "photo_dir": str(self.photo_dir),
            "video_dir": str(self.video_dir),
        }
        if device:
            payload["v4l2"] = self.v4l2_controls(device)
        else:
            payload["message"] = "No /dev/video* device is visible to Hermes."
        return payload

    def capture_photo(self, args: dict[str, Any] | None = None) -> dict[str, Any]:
        args = args or {}
        ffmpeg = self.which("ffmpeg")
        if not ffmpeg:
            return self._failure("ffmpeg is not installed")
        device = self._resolve_device(args.get("device"))
        if not device:
            return self._failure("No camera device found. Connect the camera in webcam/UVC mode so /dev/video* appears.")

        width = self._int(args.get("width"), 1920, 160, 7680)
        height = self._int(args.get("height"), 1080, 120, 4320)
        input_format = str(args.get("input_format") or "mjpeg").strip().lower()
        timeout = self._int(args.get("timeout_seconds"), 15, 1, 120)
        output = self._output_path(args.get("output_path"), self.photo_dir, "hermes-photo", ".jpg")

        argv = [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "video4linux2",
        ]
        if input_format:
            argv.extend(["-input_format", input_format])
        argv.extend([
            "-video_size",
            f"{width}x{height}",
            "-i",
            device,
            "-frames:v",
            "1",
            str(output),
        ])

        proc = self.runner(argv, float(timeout))
        if proc.returncode != 0:
            return self._failure(f"Photo capture failed: {proc.stderr.strip() or proc.stdout.strip()}")
        return {
            "success": True,
            "path": str(output),
            "device": device,
            "size": output.stat().st_size if output.exists() else 0,
            "probe": self.probe_media(output),
        }

    def record_video(self, args: dict[str, Any] | None = None) -> dict[str, Any]:
        args = args or {}
        action = str(args.get("action") or "status").strip().lower()
        if action == "status":
            return {"success": True, "recording": self.recording_state()}
        if action == "stop":
            return self.stop_recording()
        if action != "start":
            return self._failure("action must be one of: start, stop, status")
        return self.start_recording(args)

    def start_recording(self, args: dict[str, Any]) -> dict[str, Any]:
        existing = self.recording_state()
        if existing and existing.get("running"):
            return self._failure(f"Recording already running with pid {existing['pid']}. Stop it before starting another.")

        ffmpeg = self.which("ffmpeg")
        if not ffmpeg:
            return self._failure("ffmpeg is not installed")
        device = self._resolve_device(args.get("device"))
        if not device:
            return self._failure("No camera device found. Connect the camera in webcam/UVC mode so /dev/video* appears.")

        width = self._int(args.get("width"), 1920, 160, 7680)
        height = self._int(args.get("height"), 1080, 120, 4320)
        fps = self._int(args.get("fps"), 30, 1, 120)
        input_format = str(args.get("input_format") or "mjpeg").strip().lower()
        duration = args.get("duration_seconds")
        duration_s = self._int(duration, 0, 0, 24 * 60 * 60) if duration is not None else 0
        output = self._output_path(args.get("output_path"), self.video_dir, "hermes-video", ".mp4")
        self.state_dir.mkdir(parents=True, exist_ok=True)
        log_path = self.state_dir / "ffmpeg-recording.log"

        argv = [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "warning",
            "-y",
            "-f",
            "video4linux2",
        ]
        if input_format:
            argv.extend(["-input_format", input_format])
        argv.extend([
            "-framerate",
            str(fps),
            "-video_size",
            f"{width}x{height}",
            "-i",
            device,
        ])
        if duration_s:
            argv.extend(["-t", str(duration_s)])
        argv.extend(["-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", str(output)])

        with log_path.open("ab") as log_file:
            proc = self.popen(argv, stdout=log_file, stderr=log_file, start_new_session=True)
        self.sleep(self.startup_probe_seconds)
        if proc.poll() is not None:
            self.clear_recording_state()
            return self._failure(f"Video recording failed to start: {self._tail(log_path) or f'ffmpeg exited {proc.poll()}'}")

        state = {
            "pid": proc.pid,
            "path": str(output),
            "device": device,
            "started_at": datetime.now().isoformat(timespec="seconds"),
            "duration_seconds": duration_s or None,
            "log_path": str(log_path),
            "command": argv,
            "motion_started": False,
        }
        self.write_recording_state(state)

        motion_path = args.get("motion_path")
        if isinstance(motion_path, list) and motion_path:
            self._start_motion_thread(device, motion_path, self._int(args.get("motion_step_ms"), 100, 20, 2000))
            state["motion_started"] = True
            self.write_recording_state(state)

        return {"success": True, "recording": state}

    def stop_recording(self) -> dict[str, Any]:
        state = self.recording_state()
        if not state or not state.get("pid"):
            self.clear_recording_state()
            return {"success": True, "stopped": False, "message": "No active camera recording."}
        stopped = self._terminate_pid(int(state["pid"]))
        path = Path(str(state.get("path") or ""))
        self.clear_recording_state()
        return {"success": stopped, "stopped": stopped, "path": str(path), "probe": self.probe_media(path)}

    def move(self, args: dict[str, Any] | None = None) -> dict[str, Any]:
        args = args or {}
        action = str(args.get("action") or "list_controls").strip().lower()
        device = self._resolve_device(args.get("device"))
        if not device:
            return self._failure("No camera device found. Connect the camera in webcam/UVC mode so /dev/video* appears.")
        if action == "list_controls":
            return {"success": True, "device": device, "v4l2": self.v4l2_controls(device)}
        if action == "set":
            axis = str(args.get("axis") or "").strip().lower()
            if axis not in PTZ_CONTROLS:
                return self._failure(f"axis must be one of: {', '.join(sorted(PTZ_CONTROLS))}")
            if args.get("value") is None:
                return self._failure("value is required for action='set'")
            return self.set_v4l2_control(device, PTZ_CONTROLS[axis], int(args["value"]))
        if action in {"smooth", "smooth_path"}:
            path = args.get("path")
            if not isinstance(path, list):
                return self._failure("path must be a list of waypoints for action='smooth_path'")
            return self.smooth_move(device, path, step_ms=self._int(args.get("step_ms"), 100, 20, 2000))
        if action == "home":
            return self.move_home(device, args)
        return self._failure("action must be one of: list_controls, set, smooth_path, home")

    def interpret(self, args: dict[str, Any] | None = None) -> dict[str, Any]:
        args = args or {}
        agy = self.which("agy")
        if not agy:
            return self._failure("agy is not installed")
        raw_path = args.get("path")
        media_path = Path(str(raw_path)).expanduser() if raw_path else self.latest_media(str(args.get("kind") or "").strip().lower() or None)
        if media_path is None:
            return self._failure("No captured media found. Provide path or capture a photo/video first.")
        if not media_path.exists():
            return self._failure(f"Media file does not exist: {media_path}")

        prompt = str(args.get("prompt") or "Analyze this camera media. Describe what is visible, notable motion or changes, and any quality issues.").strip()
        model = str(args.get("model") or "").strip()
        timeout_s = self._int(args.get("timeout_seconds"), 300, 30, 1800)
        composed = (
            f"{prompt}\n\n"
            f"Media path: {media_path}\n"
            "Use any available multimodal/media understanding capability. If direct video understanding is unavailable, "
            "inspect representative frames or explain the limitation clearly."
        )
        argv = [agy]
        if model:
            argv.extend(["--model", model])
        argv.extend(["--print-timeout", f"{timeout_s}s", "--add-dir", str(media_path.parent), "--print", composed])
        proc = self.runner(argv, float(timeout_s + 30))
        if proc.returncode != 0:
            return self._failure(f"agy interpretation failed: {proc.stderr.strip() or proc.stdout.strip()}")
        return {"success": True, "path": str(media_path), "analysis": proc.stdout.strip(), "stderr": proc.stderr.strip()}

    def v4l2_controls(self, device: str) -> dict[str, Any]:
        v4l2 = self.which("v4l2-ctl")
        if not v4l2:
            return {"available": False, "error": "v4l2-ctl is not installed"}
        proc = self.runner([v4l2, "-d", device, "--list-ctrls"], 10)
        result: dict[str, Any] = {"available": proc.returncode == 0, "raw": proc.stdout.strip(), "stderr": proc.stderr.strip()}
        controls: dict[str, dict[str, int]] = {}
        pattern = re.compile(r"^\s*([A-Za-z0-9_]+).*min=(-?\d+).*max=(-?\d+).*step=(-?\d+).*default=(-?\d+).*value=(-?\d+)")
        for line in proc.stdout.splitlines():
            match = pattern.search(line)
            if not match:
                continue
            name, minimum, maximum, step, default, value = match.groups()
            controls[name] = {
                "min": int(minimum),
                "max": int(maximum),
                "step": int(step),
                "default": int(default),
                "value": int(value),
            }
        result["controls"] = controls
        return result

    def set_v4l2_control(self, device: str, control: str, value: int) -> dict[str, Any]:
        v4l2 = self.which("v4l2-ctl")
        if not v4l2:
            return self._failure("v4l2-ctl is not installed")
        argv = [v4l2, "-d", device, "--set-ctrl", f"{control}={value}"]
        proc = self.runner(argv, 10)
        return {"success": proc.returncode == 0, "command": argv, "returncode": proc.returncode, "stdout": proc.stdout.strip(), "stderr": proc.stderr.strip()}

    def smooth_move(self, device: str, path: list[dict[str, Any]], *, step_ms: int = 100) -> dict[str, Any]:
        if not path:
            return self._failure("path must contain at least one waypoint")
        if not self.which("v4l2-ctl"):
            return self._failure("v4l2-ctl is not installed")

        current = self._current_ptz_values(device)
        events: list[dict[str, Any]] = []
        for waypoint in path:
            duration_ms = self._int(waypoint.get("duration_ms", 1000), 1000, 0, 60000)
            steps = max(1, duration_ms // max(20, step_ms))
            targets = {axis: int(waypoint[axis]) for axis in PTZ_CONTROLS if axis in waypoint and waypoint[axis] is not None}
            start = {axis: current.get(axis, targets[axis]) for axis in targets}
            for index in range(1, steps + 1):
                ratio = index / steps
                for axis, target in targets.items():
                    value = round(start[axis] + (target - start[axis]) * ratio)
                    result = self.set_v4l2_control(device, PTZ_CONTROLS[axis], value)
                    if not result.get("success"):
                        return {"success": False, "error": f"Failed to set {axis}", "result": result, "events": events}
                    current[axis] = value
                self.sleep(duration_ms / steps / 1000 if duration_ms else 0)
            events.append({"target": targets, "duration_ms": duration_ms})
        return {"success": True, "device": device, "events": events, "final": current}

    def move_home(self, device: str, args: dict[str, Any]) -> dict[str, Any]:
        controls = self.v4l2_controls(device).get("controls") or {}
        waypoint: dict[str, Any] = {"duration_ms": self._int(args.get("duration_ms"), 1000, 0, 60000)}
        for axis, control in PTZ_CONTROLS.items():
            info = controls.get(control)
            if isinstance(info, dict) and isinstance(info.get("default"), int):
                waypoint[axis] = info["default"]
        if len(waypoint) == 1:
            return self._failure("No default pan/tilt/zoom/focus controls found on this camera.")
        return self.smooth_move(device, [waypoint], step_ms=self._int(args.get("step_ms"), 100, 20, 2000))

    def recording_state(self) -> dict[str, Any] | None:
        try:
            data = json.loads(self.recording_state_path.read_text(encoding="utf-8"))
        except Exception:
            return None
        pid = data.get("pid")
        if not isinstance(pid, int):
            return None
        data["running"] = self.pid_alive(pid)
        return data

    def write_recording_state(self, data: dict[str, Any]) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.recording_state_path.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")

    def clear_recording_state(self) -> None:
        try:
            self.recording_state_path.unlink()
        except FileNotFoundError:
            pass

    def probe_media(self, path: Path) -> dict[str, Any]:
        ffprobe = self.which("ffprobe")
        if not ffprobe or not path.exists():
            return {}
        proc = self.runner(
            [
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "format=duration,size:stream=codec_type,codec_name,width,height,r_frame_rate",
                "-of",
                "json",
                str(path),
            ],
            15,
        )
        if proc.returncode != 0:
            return {"ffprobe_error": proc.stderr.strip()}
        try:
            return json.loads(proc.stdout or "{}")
        except json.JSONDecodeError:
            return {"ffprobe_raw": proc.stdout.strip()}

    def latest_media(self, kind: str | None = None) -> Path | None:
        suffixes = {
            "photo": {".jpg", ".jpeg", ".png", ".webp"},
            "video": {".mp4", ".mov", ".mkv", ".webm"},
        }
        allowed = suffixes.get(kind or "", set().union(*suffixes.values()))
        candidates: list[Path] = []
        for root in [self.photo_dir, self.video_dir]:
            if root.exists():
                candidates.extend(path for path in root.iterdir() if path.is_file() and path.suffix.lower() in allowed)
        return max(candidates, key=lambda path: path.stat().st_mtime) if candidates else None

    def _start_motion_thread(self, device: str, motion_path: list[dict[str, Any]], step_ms: int) -> None:
        def run_motion() -> None:
            try:
                self.smooth_move(device, motion_path, step_ms=step_ms)
            except Exception:
                pass

        threading.Thread(target=run_motion, name="hermes-camera-motion", daemon=True).start()

    def _current_ptz_values(self, device: str) -> dict[str, int]:
        controls = self.v4l2_controls(device).get("controls") or {}
        values: dict[str, int] = {}
        for axis, control in PTZ_CONTROLS.items():
            info = controls.get(control)
            if isinstance(info, dict) and isinstance(info.get("value"), int):
                values[axis] = int(info["value"])
        return values

    def _resolve_device(self, device: Any = None) -> str | None:
        if device:
            return str(device)
        devices = self.device_lister()
        return devices[0] if devices else None

    def _output_path(self, raw: Any, default_dir: Path, prefix: str, suffix: str) -> Path:
        path = Path(str(raw)).expanduser() if raw else default_dir / f"{prefix}-{datetime.now().strftime('%Y%m%d-%H%M%S')}{suffix}"
        if not path.is_absolute():
            path = default_dir / path
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def _terminate_pid(self, pid: int, timeout_s: float = 8.0) -> bool:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            return True
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            if not self.pid_alive(pid):
                return True
            self.sleep(0.2)
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            return True
        return not self.pid_alive(pid)

    @staticmethod
    def _default_device_lister() -> list[str]:
        return sorted(str(path) for path in Path("/dev").glob("video*"))

    @staticmethod
    def _default_runner(argv: list[str], timeout: float = 30) -> ProcessResult:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
        return ProcessResult(returncode=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)

    @staticmethod
    def _default_pid_alive(pid: int) -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        proc_stat = Path("/proc") / str(pid) / "stat"
        try:
            fields = proc_stat.read_text(encoding="utf-8", errors="ignore").split()
            if len(fields) > 2 and fields[2] == "Z":
                return False
        except OSError:
            pass
        return True

    @staticmethod
    def _int(value: Any, default: int, minimum: int | None = None, maximum: int | None = None) -> int:
        try:
            parsed = int(value)
        except Exception:
            parsed = default
        if minimum is not None:
            parsed = max(minimum, parsed)
        if maximum is not None:
            parsed = min(maximum, parsed)
        return parsed

    @staticmethod
    def _failure(message: str) -> dict[str, Any]:
        return {"success": False, "error": message}

    @staticmethod
    def _tail(path: Path, limit: int = 4000) -> str:
        try:
            return path.read_text(encoding="utf-8", errors="replace")[-limit:].strip()
        except OSError:
            return ""
