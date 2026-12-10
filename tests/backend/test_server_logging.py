import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path


class ServerLoggingTest(unittest.TestCase):
    def test_startup_quiets_http_clients_and_preserves_relay_logging(self):
        probe = textwrap.dedent("""
            import logging
            import server

            for name in ("httpx", "httpcore.connection"):
                logger = logging.getLogger(name)
                logger.info("poll info")
                logger.warning("client warning")
            server.log.info("relay info")
            for name in ("uvicorn.access", "uvicorn.error"):
                logging.getLogger(name).warning("request %s", "/poll?private=value")
        """)
        with tempfile.TemporaryDirectory() as home:
            result = subprocess.run(
                [sys.executable, "-c", probe],
                cwd=Path(__file__).resolve().parents[2],
                env={"HOME": home, "PYTHONIOENCODING": "utf-8"},
                capture_output=True, encoding="utf-8", timeout=30,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("poll info", result.stderr)
        for name in ("httpx", "httpcore.connection"):
            self.assertIn(f"{name} | client warning", result.stderr)
        self.assertIn("aside-relay | relay info", result.stderr)
        for name in ("uvicorn.access", "uvicorn.error"):
            self.assertIn(f"{name} | request /poll?…", result.stderr)
        self.assertNotIn("private=value", result.stderr)
