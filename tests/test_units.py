import io

import pytest

import config
from headshot import pricing
from headshot.imaging import describe, extension_of, is_image, media_type_for, render_mock_headshot
from headshot.runner import pipeline_rules
from headshot.settings import Settings

from .conftest import make_photo


# ── settings and the pipeline's rules ─────────────────────────────────────────

def test_settings_defaults():
    s = Settings()
    assert s.mode == "live"  # real API calls unless mock is chosen explicitly
    assert s.claude_model == "claude-sonnet-5-5" and s.image_model == "gpt-image-2.5-sunburst"
    assert s.generation_params == {"size": "1536x1024", "quality": "medium", "output_format": "png",
                                   "input_fidelity": "high", "n": 1}


def test_studio_prompt_uses_light_gray_vertical_background_two_lights_and_landscape_composition():
    from stages.prompt_generator import V3_BASE_TEMPLATE

    assert "#DFDFDF" in V3_BASE_TEMPLATE
    assert "vertical luminance transition" in V3_BASE_TEMPLATE
    assert "lightest at the top" in V3_BASE_TEMPLATE
    assert "circular or radial gradient" in V3_BASE_TEMPLATE
    assert "halo around the subject" in V3_BASE_TEMPLATE
    assert "large octabox on camera-left" in V3_BASE_TEMPLATE
    assert "rectangular light behind the model on camera-right" in V3_BASE_TEMPLATE
    assert "Do not add a conventional fill light, rim light" in V3_BASE_TEMPLATE
    assert "landscape 3:2 composition" in V3_BASE_TEMPLATE
    assert "excessively tight upper-body framing" in V3_BASE_TEMPLATE
    assert "Native 3:2 landscape output" in V3_BASE_TEMPLATE
    assert "1:1 square aspect ratio" not in V3_BASE_TEMPLATE
    assert "Key light: From camera-right" not in V3_BASE_TEMPLATE
    assert "Slight natural lens vignette" not in V3_BASE_TEMPLATE


def test_apps_report_the_rules_config_py_defines():
    rules = pipeline_rules()
    assert rules["ideal"] == config.VALIDATION_THRESHOLDS
    assert rules["floors"] == config.HARD_FLOORS
    assert rules["weights"] == config.COMPOSITE_WEIGHTS
    assert rules["deliver_at"] == config.COMPOSITE_DELIVER_THRESHOLD
    assert rules["max_candidates"] == config.N_CANDIDATES


def test_config_matches_the_documented_design():
    # The values the 40dbe16 commit message and FINDINGS.md describe.
    assert config.VALIDATION_THRESHOLDS == {"face_match": 85, "attire_accuracy": 90, "background": 80, "realism": 80}
    assert config.HARD_FLOORS == {"face_match": 78, "attire_accuracy": 80, "background": 65}
    assert config.COMPOSITE_WEIGHTS == {"face_match": 0.35, "attire_accuracy": 0.30, "realism": 0.20, "background": 0.15}
    assert config.COMPOSITE_DELIVER_THRESHOLD == 82 == config.EARLY_EXIT_COMPOSITE
    assert config.N_CANDIDATES == 3 == config.MAX_RETRIES


# ── images: read-only helpers ─────────────────────────────────────────────────

def test_media_type_from_extension():
    assert media_type_for("x.JPG") == "image/jpeg"
    assert media_type_for("x.webp") == "image/webp"
    assert media_type_for("x.heic") == "image/jpeg"  # fallback, as in the stages
    assert extension_of("dir/Photo.PNG") == ".png" and extension_of("noext") == ""


def test_describe_does_not_modify_the_image():
    raw = make_photo()
    meta = describe(raw, "p.jpg")
    assert meta["bytes"] == len(raw) and meta["width"] == 900 and meta["format"] == "JPEG"
    assert is_image(raw) and not is_image(b"not an image")


def test_mock_headshot_is_a_png():
    assert render_mock_headshot(make_photo(), attempt=1, label="t")[:8] == b"\x89PNG\r\n\x1a\n"


def test_mock_headshot_preserves_native_landscape_canvas():
    from PIL import Image

    image = Image.open(io.BytesIO(render_mock_headshot(make_photo(), attempt=1, label="t")))
    assert image.size == (1536, 1024)


def test_image_generator_requests_and_preserves_native_landscape_canvas(tmp_path, monkeypatch):
    import stages.image_generator as stage_image
    from PIL import Image
    from tests import fakes

    fakes.Script.load({"images": [{"png": 7}]})
    monkeypatch.setattr(stage_image, "OpenAI", fakes.FakeOpenAI)
    source = tmp_path / "source.jpg"
    source.write_bytes(make_photo())

    output = stage_image.ImageGenerator(output_dir=str(tmp_path)).generate("studio prompt", str(source))

    assert [call["size"] for call in fakes.Script.image_calls] == ["1536x1024", "1536x1024"]
    with Image.open(output) as generated:
        assert generated.size == (1536, 1024)


def test_image_generator_rejects_a_result_with_dimensions_different_from_requested_canvas(
    tmp_path, monkeypatch
):
    import base64
    import stages.image_generator as stage_image
    from tests import fakes

    class WrongSizeOpenAI:
        def __init__(self, *args, **kwargs):
            self.images = self

        def edit(self, **kwargs):
            return type("Result", (), {
                "data": [type("ImageData", (), {
                    "b64_json": base64.b64encode(fakes.png(3)).decode()
                })]
            })()

    monkeypatch.setattr(stage_image, "OpenAI", WrongSizeOpenAI)
    source = tmp_path / "source.jpg"
    source.write_bytes(make_photo())

    with pytest.raises(RuntimeError, match="unexpected dimensions"):
        stage_image.ImageGenerator(output_dir=str(tmp_path)).generate("studio prompt", str(source))


# ── pricing ───────────────────────────────────────────────────────────────────

def test_claude_cost():
    usage = {"input_tokens": 1_000_000, "output_tokens": 100_000, "cache_write_tokens": 10_000, "cache_read_tokens": 500_000}
    assert pricing.cost_usd("claude-sonnet-5-5", usage) == pytest.approx(3.125)


def test_image_cost_and_dated_snapshot():
    usage = {"text_input_tokens": 2_000, "image_input_tokens": 1_000, "output_tokens": 1_056}
    expected = (2_000 * 5 + 1_000 * 8 + 1_056 * 30) / 1_000_000
    assert pricing.cost_usd("gpt-image-2.5-sunburst-2026-09-08", usage) == pytest.approx(expected)


def test_unknown_model_has_no_price():
    assert pricing.cost_usd("some-new-model", {"input_tokens": 10}) is None
