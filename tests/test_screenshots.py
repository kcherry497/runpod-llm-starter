"""Headless screenshots at 1280×800, 2× device pixel ratio (runs tests/shoot_ui.py in a subprocess)."""
from __future__ import annotations

import os
import subprocess
import sys
import unittest
import tempfile
from pathlib import Path

import support

from PySide6.QtGui import QImage

DEFAULT_DIR = os.environ.get("LLMSTARTER_SHOTS_DIR") or os.path.join(tempfile.gettempdir(), "llmstarter-shots")
REQUIRED = ("home", "deploy_review", "deploy_ready", "credentials")


class ScreenshotTest(unittest.TestCase):
    def test_screenshots_at_2x(self) -> None:
        out = Path(os.environ.get("LLMSTARTER_SHOTS_DIR") or DEFAULT_DIR)
        out.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_SCALE_FACTOR="2")
        proc = subprocess.run([sys.executable, str(support.TESTS / "shoot_ui.py"), str(out)], env=env,
                              capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])
        self.assertIn("wrote", proc.stdout)
        for name in REQUIRED:
            image = QImage(str(out / f"{name}.png"))
            self.assertFalse(image.isNull(), name)
            self.assertEqual((image.width(), image.height()), (2560, 1600), name)


if __name__ == "__main__":
    unittest.main()
