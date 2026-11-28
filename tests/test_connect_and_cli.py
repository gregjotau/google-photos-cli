import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


def load_cli():
    spec = importlib.util.spec_from_file_location(
        "google_photos_cli_test", Path(__file__).parents[1] / "google-photos-cli.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ConnectAndCLI(unittest.TestCase):
    def test_cdp_url_requires_loopback(self):
        cli = load_cli()
        self.assertEqual(
            cli.validate_cdp_url("http://127.0.0.1:9222"), "http://127.0.0.1:9222"
        )
        self.assertEqual(
            cli.validate_cdp_url("http://localhost:9222"), "http://localhost:9222"
        )
        for bad in (
            "http://example.com:9222",
            "ws://127.0.0.1:9222",
            "http://192.168.1.5:9222",
        ):
            with self.assertRaises(ValueError):
                cli.validate_cdp_url(bad)

    def test_connect_and_video_batch_flags(self):
        cli = load_cli()
        p = cli.parser()
        args = p.parse_args(["connect", "--existing"])
        self.assertTrue(args.existing)
        self.assertIsNone(args.cdp_url)

        args = p.parse_args(["connect", "--cdp-url"])
        self.assertEqual(args.cdp_url, "http://127.0.0.1:9222")

        args = p.parse_args(["bootstrap", "--copy"])
        self.assertTrue(args.copy)

        args = p.parse_args(["videos", "--compact-av1", "--batch-size", "10"])
        self.assertEqual(args.batch_size, 10)
        with self.assertRaises(SystemExit):
            p.parse_args(["videos", "--batch-size", "11"])

    def test_write_bootstrap_and_clipboard_fallback(self):
        cli = load_cli()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dest, code = cli.write_bootstrap(root, "secret-test-key")
            self.assertEqual(dest, root / "bootstrap.js")
            self.assertIn("secret-test-key", code)
            self.assertEqual(dest.read_text(), code)
        with patch("shutil.which", return_value=None):
            self.assertIsNone(cli.copy_to_clipboard("test"))

    def test_status_reports_video_byte_savings(self):
        cli = load_cli()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vdir = root / "work-video" / "vid1"
            vdir.mkdir(parents=True)
            (vdir / "state.json").write_text(
                json.dumps(
                    {
                        "original_key": "vid1",
                        "stage": "trashed",
                        "original_bytes": 5_000_000,
                        "encoded_bytes": 2_000_000,
                    }
                )
            )
            result = cli.status(root)
            self.assertEqual(result["video_original_bytes_replaced"], 5_000_000)
            self.assertEqual(result["video_encoded_bytes_uploaded"], 2_000_000)
            self.assertEqual(result["video_bytes_saved"], 3_000_000)


if __name__ == "__main__":
    unittest.main()
