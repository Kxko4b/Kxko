import base64
import io
import json
import unittest
from unittest.mock import patch, MagicMock

from PIL import Image

import internet_image_tools as image_tools


def make_image(format="PNG", size=(100, 80)):
    output = io.BytesIO()
    Image.new("RGB", size, "white").save(output, format=format)
    return output.getvalue()


class FakeBudget:
    def __init__(self):
        self.checks = 0
        self.model_calls = 0

    def check_time(self):
        self.checks += 1
        return 45

    def begin_model_call(self):
        self.model_calls += 1
        return 45


class FakeResponse:
    def __init__(self, data):
        self.data = data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self.data


class InternetImageTests(unittest.TestCase):

    def test_accepts_valid_png(self):
        data = make_image("PNG")
        normalized, dimensions = image_tools._normalize_image(
            data, "image/png"
        )

        self.assertEqual(dimensions, (100, 80))
        self.assertTrue(normalized.startswith(b"\x89PNG\r\n\x1a\n"))

    def test_accepts_valid_jpeg(self):
        data = make_image("JPEG")
        normalized, dimensions = image_tools._normalize_image(
            data, "image/jpeg"
        )

        self.assertTrue(normalized.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(dimensions, (100, 80))

    def test_accepts_valid_webp(self):
        data = make_image("WEBP")
        normalized, dimensions = image_tools._normalize_image(
            data, "image/webp"
        )

        self.assertTrue(normalized.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(dimensions, (100, 80))

    def test_rejects_mismatched_content_type(self):
        with self.assertRaises(ValueError):
            image_tools._normalize_image(
                make_image("PNG"),
                "image/jpeg",
            )

    def test_rejects_unsupported_image_format(self):
        with self.assertRaises(ValueError):
            image_tools._normalize_image(
                make_image("BMP"),
                "image/bmp",
            )

    def test_rejects_corrupt_image(self):
        with self.assertRaises(ValueError):
            image_tools._normalize_image(
                b"not an actual image",
                "image/png",
            )

    def test_rejects_excessive_image_dimensions(self):
        data = make_image(
            "PNG",
            (image_tools.MAX_IMAGE_DIMENSION + 1, 10),
        )

        with self.assertRaises(ValueError):
            image_tools._normalize_image(data, "image/png")

    def test_rejects_private_image_url(self):
        with self.assertRaises(ValueError):
            image_tools._download_image(
                "http://127.0.0.1/private.png"
            )

    def test_rejects_redirect_to_private_address(self):
        handler = image_tools._SafeRedirectHandler(5)

        request = MagicMock()
        response = MagicMock()
        response.headers = {}

        with patch.object(
            image_tools.browser_tools,
            "validate_url",
            side_effect=ValueError("Private address blocked"),
        ):
            with self.assertRaises(ValueError):
                handler.redirect_request(
                    request,
                    response,
                    302,
                    "Found",
                    {},
                    "http://127.0.0.1/private.png",
                )

    def test_redirect_limit_is_enforced(self):
        handler = image_tools._SafeRedirectHandler(1)
        handler.redirect_count = 1

        with self.assertRaises(ValueError):
            handler.redirect_request(
                MagicMock(),
                MagicMock(),
                302,
                "Found",
                {},
                "https://example.com/image.png",
            )

    def test_rejects_remote_ollama_endpoint(self):
        with self.assertRaises(ValueError):
            image_tools._validate_endpoint(
                "http://example.com:11434"
            )

    def test_rejects_invalid_ollama_endpoint(self):
        with self.assertRaises(ValueError):
            image_tools._validate_endpoint(
                "https://127.0.0.1:11434"
            )

    def test_strips_query_and_fragment_from_source_url(self):
        result = image_tools._safe_source_url(
            "https://example.com/image.png?token=secret#section"
        )

        self.assertEqual(
            result,
            "https://example.com/image.png",
        )

    def test_analyze_image_uses_shared_budget(self):
        budget = FakeBudget()

        report = {
            "description": "A simple diagram.",
            "visible_elements": ["A rectangle", "An arrow"],
            "text_in_image": ["Example"],
            "confidence": "high",
        }

        response_data = {
            "message": {
                "content": json.dumps(report)
            }
        }

        with (
            patch.object(
                image_tools,
                "_download_image",
                return_value=(
                    make_image(),
                    "https://example.com/image.png",
                    "image/png",
                ),
            ),
            patch.object(
                image_tools,
                "urlopen",
                create=True,
            ) as unused,
            patch(
                "urllib.request.urlopen",
                return_value=FakeResponse(
                    json.dumps(response_data).encode()
                ),
            ) as mocked_urlopen,
        ):
            result = image_tools.analyze_image(
                "https://example.com/image.png",
                "Describe the diagram.",
                budget=budget,
            )

        self.assertEqual(result["status"], "analysed")
        self.assertEqual(
            result["report"]["description"],
            "A simple diagram.",
        )
        self.assertEqual(budget.checks, 2)
        self.assertEqual(budget.model_calls, 1)
        self.assertEqual(mocked_urlopen.call_args.kwargs["timeout"], 45)

    def test_invalid_model_report_fails_gracefully(self):
        with (
            patch.object(
                image_tools,
                "_download_image",
                return_value=(
                    make_image(),
                    "https://example.com/image.png",
                    "image/png",
                ),
            ),
            patch(
                "urllib.request.urlopen",
                return_value=FakeResponse(
                    json.dumps({
                        "message": {
                            "content": '{"description": "Missing fields"}'
                        }
                    }).encode()
                ),
            ),
        ):
            result = image_tools.analyze_image(
                "https://example.com/image.png"
            )

        self.assertEqual(result["status"], "unavailable")

    def test_model_failure_does_not_raise(self):
        with (
            patch.object(
                image_tools,
                "_download_image",
                return_value=(
                    make_image(),
                    "https://example.com/image.png",
                    "image/png",
                ),
            ),
            patch(
                "urllib.request.urlopen",
                side_effect=OSError("Ollama unavailable"),
            ),
        ):
            result = image_tools.analyze_image(
                "https://example.com/image.png"
            )

        self.assertEqual(result["status"], "unavailable")
        self.assertIn("Ollama unavailable", result["reason"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
