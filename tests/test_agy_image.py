import base64
import http.server
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "client"))

import agy_image  # noqa: E402


TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
    b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
)


class AGYImageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.prefix = self.root / "oktt"
        self.prefix.mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_resolve_model_alias_default_and_passthrough(self):
        catalog = {
            "default_model": "gemini-nano-banana-3",
            "models": [
                {"id": "gemini-nano-banana-3", "label": "Nano Banana 3", "aliases": ["banana", "banana3"]},
                {"id": "gemini-3.1-flash-image", "label": "Gemini 3.1 Flash Image", "aliases": ["flash-image"]},
            ],
        }
        self.assertEqual(agy_image.resolve_image_model("", catalog), "gemini-nano-banana-3")
        self.assertEqual(agy_image.resolve_image_model("banana3", catalog), "gemini-nano-banana-3")
        self.assertEqual(agy_image.resolve_image_model("FLASH-IMAGE", catalog), "gemini-3.1-flash-image")
        self.assertEqual(agy_image.resolve_image_model("gemini-nano-banana-4", catalog), "gemini-nano-banana-4")
        with self.assertRaises(ValueError):
            agy_image.resolve_image_model("bad model/name", catalog)

    def test_whitelist_rejects_non_owl_base_url(self):
        with self.assertRaises(ValueError):
            agy_image.generate_images(
                "a cat",
                model_id="gemini-nano-banana-3",
                base_url="https://evil.example.com/antigravity",
                api_key="synthetic-key",
            )
        with self.assertRaises(ValueError):
            agy_image.generate_images(
                "a cat",
                model_id="gemini-nano-banana-3",
                base_url="https://owl.bbdao.vip/antigravity",
                api_key="",
            )

    def test_cache_save_load_and_list_command(self):
        agy_image.save_image_catalog_cache(self.prefix, {
            "default_model": "gemini-nano-banana-4",
            "models": [
                {"id": "gemini-nano-banana-4", "label": "Nano Banana 4", "aliases": ["banana", "banana4"]},
                {"id": "gemini-3.1-flash-image", "label": "Gemini 3.1 Flash Image", "aliases": ["flash-image"]},
            ],
        })
        cat, fresh = agy_image.load_cached_image_catalog(self.prefix)
        self.assertTrue(fresh)
        self.assertEqual(cat["default_model"], "gemini-nano-banana-4")

        lines = []
        rc = agy_image.run_agy_img_command(self.prefix, ["--list", "--json"], print_fn=lines.append)
        self.assertEqual(rc, 0)
        parsed = json.loads(lines[0])
        self.assertEqual(parsed["default_model"], "gemini-nano-banana-4")
        self.assertEqual(len(parsed["models"]), 2)

    def test_end_to_end_generate_with_reference_and_collision_safe_output(self):
        received = []
        ref_path = self.root / "ref.png"
        ref_path.write_bytes(TINY_PNG)
        out_path = self.root / "out.png"
        out_path.write_bytes(b"existing-file")

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                received.append((self.path, self.headers.get("x-goog-api-key"), body))
                resp = {
                    "candidates": [{
                        "content": {
                            "parts": [
                                {"text": "done"},
                                {"inlineData": {"mimeType": "image/png", "data": base64.b64encode(TINY_PNG).decode("ascii")}},
                            ]
                        }
                    }]
                }
                raw = json.dumps(resp).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *args):
                pass

        srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        port = srv.server_address[1]
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        try:
            agy_image.save_image_catalog_cache(self.prefix, {
                "default_model": "gemini-nano-banana-3",
                "models": [
                    {"id": "gemini-nano-banana-3", "label": "Nano Banana 3", "aliases": ["banana3"]},
                ],
            })
            lines = []
            env = {
                "GOOGLE_GEMINI_BASE_URL": f"http://127.0.0.1:{port}/antigravity",
                "GEMINI_API_KEY": "synthetic-test-key",
            }
            rc = agy_image.run_agy_img_command(
                self.prefix,
                [
                    "--prompt", "cyberpunk owl",
                    "--model", "banana3",
                    "--ar", "16:9",
                    "--size", "2K",
                    "--ref", str(ref_path),
                    "--output", str(out_path),
                    "--json",
                ],
                environ=env,
                print_fn=lines.append,
                _allow_insecure_test_url=True,
            )
            self.assertEqual(rc, 0)
        finally:
            srv.shutdown()
            srv.server_close()

        self.assertEqual(len(received), 1)
        path, key, body = received[0]
        self.assertEqual(path, "/antigravity/v1beta/models/gemini-nano-banana-3:generateContent")
        self.assertEqual(key, "synthetic-test-key")
        self.assertEqual(body["generationConfig"]["imageConfig"], {"aspectRatio": "16:9", "imageSize": "2K"})
        self.assertEqual(len(body["contents"][0]["parts"]), 2)
        self.assertEqual(body["contents"][0]["parts"][0]["inlineData"]["mimeType"], "image/png")

        result = json.loads(lines[0])
        saved_path = Path(result["images"][0]["path"])
        # Original existing out.png must not be overwritten; auto-numbered out_2.png created instead.
        self.assertEqual(out_path.read_bytes(), b"existing-file")
        self.assertEqual(saved_path.name, "out_2.png")
        self.assertEqual(saved_path.read_bytes(), TINY_PNG)


if __name__ == "__main__":
    unittest.main()
