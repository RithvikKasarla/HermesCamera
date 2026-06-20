from __future__ import annotations

import importlib.util
import os
import sys
import unittest
from pathlib import Path
from typing import Any


class FakeContext:
    def __init__(self) -> None:
        self.tools: list[dict[str, Any]] = []

    def register_tool(self, **kwargs: Any) -> None:
        self.tools.append(kwargs)


class HermesPluginTests(unittest.TestCase):
    def test_register_adds_camera_control_tools(self) -> None:
        repo_root = Path(__file__).resolve().parents[1]
        hermes_root = Path(os.getenv("HERMES_AGENT_DIR", "/home/rithvik/.hermes/hermes-agent"))
        if not (hermes_root / "tools" / "registry.py").exists():
            self.skipTest("Hermes checkout not found; set HERMES_AGENT_DIR to run plugin registration test")
        if str(hermes_root) not in sys.path:
            sys.path.insert(0, str(hermes_root))

        plugin_file = repo_root / "hermes_plugin" / "camera_control" / "__init__.py"
        spec = importlib.util.spec_from_file_location("camera_control_plugin_under_test", plugin_file)
        self.assertIsNotNone(spec)
        self.assertIsNotNone(spec.loader)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        ctx = FakeContext()
        module.register(ctx)

        self.assertEqual(
            [tool["name"] for tool in ctx.tools],
            [
                "camera_status",
                "camera_capture_photo",
                "camera_record_video",
                "camera_move",
                "camera_interpret",
            ],
        )
        self.assertEqual({tool["toolset"] for tool in ctx.tools}, {"camera_control"})
