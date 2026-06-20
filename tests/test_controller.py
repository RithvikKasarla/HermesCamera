from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from hermes_camera_control.controller import CameraController, ProcessResult


class FakeProcess:
    def __init__(self, pid: int = 1234, returncode: int | None = None) -> None:
        self.pid = pid
        self.returncode = returncode

    def poll(self) -> int | None:
        return self.returncode


class CameraControllerTests(unittest.TestCase):
    def test_status_reports_missing_camera_and_available_tools(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            controller = CameraController(
                photo_dir=root / "photos",
                video_dir=root / "videos",
                state_dir=root / "state",
                device_lister=lambda: [],
                which=lambda name: f"/usr/bin/{name}" if name in {"ffmpeg", "agy"} else None,
            )

            result = controller.status({})

            self.assertTrue(result["success"])
            self.assertEqual(result["devices"], [])
            self.assertIsNone(result["selected_device"])
            self.assertEqual(result["tools"]["ffmpeg"], "/usr/bin/ffmpeg")
            self.assertEqual(result["tools"]["agy"], "/usr/bin/agy")
            self.assertIn("No /dev/video", result["message"])

    def test_capture_photo_saves_to_default_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output_files: list[Path] = []
            commands: list[list[str]] = []

            def run(argv: list[str], timeout: float = 30) -> ProcessResult:
                if "ffprobe" in argv[0]:
                    return ProcessResult(returncode=0, stdout="{}", stderr="")
                commands.append(argv)
                output = Path(argv[-1])
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_bytes(b"jpg")
                output_files.append(output)
                return ProcessResult(returncode=0, stdout="", stderr="")

            controller = CameraController(
                photo_dir=root / "photos",
                video_dir=root / "videos",
                state_dir=root / "state",
                device_lister=lambda: ["/dev/video9"],
                which=lambda name: f"/usr/bin/{name}" if name in {"ffmpeg", "ffprobe"} else None,
                runner=run,
            )

            result = controller.capture_photo({"width": 1280, "height": 720})

            self.assertTrue(result["success"])
            self.assertEqual(result["device"], "/dev/video9")
            self.assertEqual(Path(result["path"]).parent, root / "photos")
            self.assertEqual(output_files, [Path(result["path"])])
            self.assertIn("-input_format", commands[0])
            self.assertIn("mjpeg", commands[0])

    def test_record_video_starts_quickly_and_persists_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            launched: list[list[str]] = []

            def popen(argv: list[str], stdout=None, stderr=None, start_new_session: bool = False) -> FakeProcess:
                launched.append(argv)
                return FakeProcess(pid=4321, returncode=None)

            controller = CameraController(
                photo_dir=root / "photos",
                video_dir=root / "videos",
                state_dir=root / "state",
                device_lister=lambda: ["/dev/video0"],
                which=lambda name: f"/usr/bin/{name}" if name == "ffmpeg" else None,
                popen=popen,
                sleep=lambda _: None,
                pid_alive=lambda pid: pid == 4321,
            )

            result = controller.record_video({"action": "start", "duration_seconds": 5, "fps": 60})

            self.assertTrue(result["success"])
            self.assertEqual(result["recording"]["pid"], 4321)
            self.assertTrue(result["recording"]["path"].endswith(".mp4"))
            self.assertIn("-framerate", launched[0])
            self.assertIn("60", launched[0])
            self.assertIn("-input_format", launched[0])
            self.assertIn("mjpeg", launched[0])
            self.assertIn("-t", launched[0])

    def test_smooth_move_uses_public_waypoint_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            set_values: list[str] = []

            def run(argv: list[str], timeout: float = 30) -> ProcessResult:
                if "--list-ctrls" in argv:
                    return ProcessResult(
                        returncode=0,
                        stdout="pan_absolute 0x009a0908 (int) : min=-36000 max=36000 step=3600 default=0 value=0\n",
                        stderr="",
                    )
                if "--set-ctrl" in argv:
                    set_values.append(argv[-1])
                    return ProcessResult(returncode=0, stdout="", stderr="")
                raise AssertionError(argv)

            controller = CameraController(
                photo_dir=root / "photos",
                video_dir=root / "videos",
                state_dir=root / "state",
                device_lister=lambda: ["/dev/video0"],
                which=lambda name: "/usr/bin/v4l2-ctl" if name == "v4l2-ctl" else None,
                runner=run,
                sleep=lambda _: None,
            )

            result = controller.move({"action": "smooth_path", "path": [{"pan": 7200, "duration_ms": 200}], "step_ms": 100})

            self.assertTrue(result["success"])
            self.assertEqual(set_values, ["pan_absolute=3600", "pan_absolute=7200"])

    def test_interpret_uses_agy_with_media_directory_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            media = root / "videos" / "clip.mp4"
            media.parent.mkdir(parents=True)
            media.write_bytes(b"video")
            commands: list[list[str]] = []

            def run(argv: list[str], timeout: float = 30) -> ProcessResult:
                commands.append(argv)
                return ProcessResult(returncode=0, stdout="A camera view with motion.", stderr="")

            controller = CameraController(
                photo_dir=root / "photos",
                video_dir=root / "videos",
                state_dir=root / "state",
                which=lambda name: "/usr/bin/agy" if name == "agy" else None,
                runner=run,
            )

            result = controller.interpret({"path": str(media), "prompt": "What changed?", "model": "Gemini 3.5 Flash (Low)"})

            self.assertTrue(result["success"])
            self.assertEqual(result["analysis"], "A camera view with motion.")
            self.assertEqual(commands[0][:5], ["/usr/bin/agy", "--model", "Gemini 3.5 Flash (Low)", "--print-timeout", "300s"])
            self.assertIn(str(media.parent), commands[0])


if __name__ == "__main__":
    unittest.main()
