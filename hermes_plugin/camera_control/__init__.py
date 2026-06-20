from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from hermes_camera_control.controller import CameraController
from tools.registry import tool_error, tool_result

COMMON_STRING = {"type": "string"}


def _controller() -> CameraController:
    return CameraController()


def _to_tool_response(payload: dict[str, Any]) -> str:
    if payload.get("success") is False:
        return tool_error(str(payload.get("error") or "Camera control failed"))
    return tool_result(payload)


def _handle_status(args: dict, **_: Any) -> str:
    return _to_tool_response(_controller().status(args))


def _handle_capture_photo(args: dict, **_: Any) -> str:
    return _to_tool_response(_controller().capture_photo(args))


def _handle_record_video(args: dict, **_: Any) -> str:
    return _to_tool_response(_controller().record_video(args))


def _handle_move(args: dict, **_: Any) -> str:
    return _to_tool_response(_controller().move(args))


def _handle_interpret(args: dict, **_: Any) -> str:
    return _to_tool_response(_controller().interpret(args))


CAMERA_STATUS_SCHEMA = {
    "name": "camera_status",
    "description": "Inspect local camera availability, camera control tools, current recording state, and optional UVC controls for a selected device.",
    "parameters": {
        "type": "object",
        "properties": {"device": COMMON_STRING},
    },
}

CAMERA_CAPTURE_PHOTO_SCHEMA = {
    "name": "camera_capture_photo",
    "description": "Capture a still photo from a local UVC/webcam device using ffmpeg. Saves to ~/Pictures/Camera by default.",
    "parameters": {
        "type": "object",
        "properties": {
            "device": COMMON_STRING,
            "output_path": COMMON_STRING,
            "width": {"type": "integer"},
            "height": {"type": "integer"},
            "input_format": COMMON_STRING,
            "timeout_seconds": {"type": "integer"},
        },
    },
}

CAMERA_RECORD_VIDEO_SCHEMA = {
    "name": "camera_record_video",
    "description": "Start, stop, or check a local camera recording. Optional motion_path moves UVC pan/tilt/zoom smoothly while recording.",
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["start", "stop", "status"]},
            "device": COMMON_STRING,
            "output_path": COMMON_STRING,
            "width": {"type": "integer"},
            "height": {"type": "integer"},
            "fps": {"type": "integer"},
            "input_format": COMMON_STRING,
            "duration_seconds": {"type": "integer"},
            "motion_path": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "pan": {"type": "integer"},
                        "tilt": {"type": "integer"},
                        "zoom": {"type": "integer"},
                        "focus": {"type": "integer"},
                        "duration_ms": {"type": "integer"},
                    },
                },
            },
            "motion_step_ms": {"type": "integer"},
        },
        "required": ["action"],
    },
}

CAMERA_MOVE_SCHEMA = {
    "name": "camera_move",
    "description": "List or set UVC camera controls, or move pan/tilt/zoom/focus smoothly across waypoints using v4l2-ctl when the camera exposes those controls.",
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["list_controls", "set", "smooth_path", "home"]},
            "device": COMMON_STRING,
            "axis": {"type": "string", "enum": ["pan", "tilt", "zoom", "focus"]},
            "value": {"type": "integer"},
            "path": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "pan": {"type": "integer"},
                        "tilt": {"type": "integer"},
                        "zoom": {"type": "integer"},
                        "focus": {"type": "integer"},
                        "duration_ms": {"type": "integer"},
                    },
                },
            },
            "duration_ms": {"type": "integer"},
            "step_ms": {"type": "integer"},
        },
        "required": ["action"],
    },
}

CAMERA_INTERPRET_SCHEMA = {
    "name": "camera_interpret",
    "description": "Ask the Antigravity CLI (agy) to interpret a captured photo or video. Uses the latest media when path is omitted.",
    "parameters": {
        "type": "object",
        "properties": {
            "path": COMMON_STRING,
            "kind": {"type": "string", "enum": ["photo", "video"]},
            "prompt": COMMON_STRING,
            "model": COMMON_STRING,
            "timeout_seconds": {"type": "integer"},
        },
    },
}


def register(ctx) -> None:
    for name, schema, handler, description in (
        ("camera_status", CAMERA_STATUS_SCHEMA, _handle_status, "camera status and diagnostics"),
        ("camera_capture_photo", CAMERA_CAPTURE_PHOTO_SCHEMA, _handle_capture_photo, "capture a still image"),
        ("camera_record_video", CAMERA_RECORD_VIDEO_SCHEMA, _handle_record_video, "start, stop, and inspect recordings"),
        ("camera_move", CAMERA_MOVE_SCHEMA, _handle_move, "move UVC pan/tilt/zoom controls"),
        ("camera_interpret", CAMERA_INTERPRET_SCHEMA, _handle_interpret, "interpret captured media with agy"),
    ):
        ctx.register_tool(
            name=name,
            toolset="camera_control",
            schema=schema,
            handler=handler,
            description=description,
            emoji="📷",
        )
