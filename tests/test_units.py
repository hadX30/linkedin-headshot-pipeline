import io

import pytest

import config
from tests import fakes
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


def test_prompt_keeps_crossed_arms_preferred_on_initial_and_retry_prompts():
    from stages.prompt_generator import GENERATOR_SYSTEM_PROMPT, V3_BASE_TEMPLATE

    assert "Preferred — Arms crossed" in V3_BASE_TEMPLATE
    assert "not an equally preferred alternative" in V3_BASE_TEMPLATE
    assert "Keep crossed arms as the preferred pose in every initial and retry prompt" in GENERATOR_SYSTEM_PROMPT
    assert "merely because the source has relaxed arms" in GENERATOR_SYSTEM_PROMPT
    assert "Face: Keep every facial feature exactly" in V3_BASE_TEMPLATE
    assert "PRESERVE TRADITIONAL AND CULTURAL ATTIRE" in V3_BASE_TEMPLATE


def test_orientation_policy_keeps_three_quarter_as_default_and_frontal_is_conditional():
    from stages.prompt_generator import GENERATOR_SYSTEM_PROMPT, V3_BASE_TEMPLATE

    assert "Prefer a three-quarter view" in V3_BASE_TEMPLATE
    assert "unless persistent retry state explicitly records both" in GENERATOR_SYSTEM_PROMPT
    assert "Preserve the original frontal orientation only when" in V3_BASE_TEMPLATE


def test_orientation_risk_requires_both_frontal_acceptability_and_explicit_linked_feedback():
    from pipeline import _should_preserve_frontal_orientation

    acceptable_frontal = {"photo_quality": {
        "face_angle": "frontal", "face_visible": True, "resolution_sufficient": True
    }}
    unacceptable_frontal = {"photo_quality": {
        "face_angle": "frontal", "face_visible": False, "resolution_sufficient": True
    }}
    explicit_risk = {"face_match": {"issues": [
        "The head turned, making the cheeks and jaw proportions look narrower than the source."
    ]}}
    no_risk = {"face_match": {"issues": ["The eyebrows are slightly more defined."]}}

    assert not _should_preserve_frontal_orientation(acceptable_frontal, no_risk)
    assert not _should_preserve_frontal_orientation(unacceptable_frontal, no_risk)
    assert _should_preserve_frontal_orientation(acceptable_frontal, explicit_risk)
    assert not _should_preserve_frontal_orientation(unacceptable_frontal, explicit_risk)


def test_retry_state_accumulates_valid_pose_orientation_and_prior_guidance():
    from pipeline import _accumulate_retry_state

    analysis = {"photo_quality": {
        "face_angle": "frontal", "face_visible": True, "resolution_sufficient": True
    }}
    first = {
        "pose": {"type": "relaxed_arms", "pass": True,
                 "fallback_reason": "identity_or_attire_preservation"},
        "face_match": {"issues": ["The head turned and the face proportions appear narrower."]},
        "overall": {"retry_guidance": "Keep the original thobe pocket position."},
    }
    second = {"pose": {"type": "crossed_arms", "pass": False, "fallback_reason": None},
              "face_match": {"issues": []},
              "overall": {"retry_guidance": "Preserve the ghutra folds."}}

    state = _accumulate_retry_state({}, analysis, first)
    state = _accumulate_retry_state(state, analysis, second)
    assert state["pose"] == "relaxed_arms"
    assert state["pose_reason"] == "identity_or_attire_preservation"
    assert state["face_orientation"] == "preserve_original_frontal"
    assert state["validator_guidance"] == [
        "Keep the original thobe pocket position.", "Preserve the ghutra folds."
    ]


def test_frontal_preservation_keeps_three_quarter_body_turn_and_relaxed_pose_constraints():
    from stages.prompt_generator import enforce_retry_constraints

    prompt = (
        "Pose: arms crossed at chest level.\n"
        "Face angle: adjust the face to a three-quarter view.\n"
        "For women in hijab or abaya, use a natural three-quarter body turn (20-30 degrees), "
        "shoulders angled to camera, with hands relaxed at sides or lightly clasped in front.\n"
        "Keep the original facial identity and thobe."
    )
    constrained = enforce_retry_constraints(prompt, {
        "pose": "relaxed_arms",
        "pose_reason": "identity_or_attire_preservation",
        "face_orientation": "preserve_original_frontal",
    })
    assert "arms crossed at chest level" not in constrained
    assert "Face angle: adjust the face to a three-quarter view" not in constrained
    assert "three-quarter body turn (20-30 degrees)" in constrained
    assert "shoulders angled to camera" in constrained
    assert "hands relaxed at sides or lightly clasped in front" in constrained
    assert "Do not cross the arms" in constrained
    assert "Do not turn the face or head" in constrained
    assert "Keep the original facial identity and thobe" in constrained


@pytest.mark.parametrize("face_line", [
    "Face angle: turn the face to a three-quarter view.",
    "Turn the head to a three-quarter angle while keeping the shoulders natural.",
])
def test_frontal_preservation_constrains_face_but_preserves_three_quarter_body(face_line):
    from stages.prompt_generator import enforce_retry_constraints

    body_line = "Body orientation: three-quarter turn, shoulders angled to camera, torso natural."
    constrained = enforce_retry_constraints(
        f"{face_line}\n{body_line}",
        {"face_orientation": "preserve_original_frontal"},
    )

    assert face_line not in constrained
    assert body_line in constrained
    assert "Do not turn the face or head" in constrained


def test_frontal_face_preservation_keeps_explicit_frontal_body_instructions():
    from stages.prompt_generator import enforce_retry_constraints

    prompt = (
        "Face orientation: maintain the original frontal view.\n"
        "Body orientation: keep the torso and shoulders frontal."
    )
    constrained = enforce_retry_constraints(prompt, {
        "face_orientation": "preserve_original_frontal",
    })

    assert "Face orientation: maintain the original frontal view." in constrained
    assert "Body orientation: keep the torso and shoulders frontal." in constrained
    assert "Do not turn the face or head" in constrained


def test_frontal_preservation_removes_only_face_clause_when_body_and_attire_share_line():
    from stages.prompt_generator import enforce_retry_constraints

    prompt = (
        "Turn the head to a three-quarter angle while keeping a natural three-quarter body turn, "
        "shoulders angled to camera, and preserving the original abaya draping."
    )
    constrained = enforce_retry_constraints(
        prompt, {"face_orientation": "preserve_original_frontal"}
    )

    assert "Turn the head to a three-quarter angle" not in constrained
    assert "natural three-quarter body turn" in constrained
    assert "shoulders angled to camera" in constrained
    assert "original abaya draping" in constrained


def test_frontal_preservation_inactive_keeps_face_and_body_studio_preferences_unchanged():
    from stages.prompt_generator import enforce_retry_constraints

    prompt = (
        "Face angle: prefer a three-quarter view, face turned slightly toward the key light.\n"
        "Body orientation: natural three-quarter turn, shoulders angled to camera."
    )
    assert enforce_retry_constraints(prompt, {}) == prompt


def test_frontal_preservation_removes_unqualified_three_quarter_face_view_wording():
    from stages.prompt_generator import enforce_retry_constraints

    prompt = (
        "Prefer a three-quarter view (approximately 30-45 degrees), with the face turned slightly.\n"
        "Use the original natural three-quarter body turn for the abaya."
    )
    constrained = enforce_retry_constraints(
        prompt, {"face_orientation": "preserve_original_frontal"}
    )

    assert "Prefer a three-quarter view" not in constrained
    assert "three-quarter body turn for the abaya" in constrained


def test_pose_constraints_do_not_remove_unrelated_body_orientation_or_pose_instructions():
    from stages.prompt_generator import enforce_retry_constraints

    prompt = (
        "Preferred — arms crossed at chest level, relaxed and slightly asymmetric.\n"
        "Use a natural three-quarter body turn, shoulders angled to camera.\n"
        "Keep the abaya draping and coverage exact; hands relaxed at sides if fallback applies."
    )
    preferred = enforce_retry_constraints(prompt, {})
    assert "arms crossed at chest level" in preferred
    assert "three-quarter body turn" in preferred
    assert "hands relaxed at sides" in preferred

    fallback = enforce_retry_constraints(prompt, {
        "pose": "relaxed_arms",
        "pose_reason": "identity_or_attire_preservation",
    })
    assert "arms crossed at chest level" not in fallback
    assert "three-quarter body turn" in fallback
    assert "shoulders angled to camera" in fallback
    assert "abaya draping and coverage exact" in fallback
    assert "hands relaxed at sides" in fallback


def test_face_and_body_constraints_persist_across_retries_without_cross_job_leakage():
    from pipeline import _accumulate_retry_state
    from stages.prompt_generator import enforce_retry_constraints

    analysis = {"photo_quality": {
        "face_angle": "frontal", "face_visible": True, "resolution_sufficient": True
    }}
    report = {
        "pose": {"type": "relaxed_arms", "pass": True,
                 "fallback_reason": "identity_or_attire_preservation"},
        "face_match": {"issues": [
            "The head turn makes the cheeks and jaw proportions narrower than the source."
        ]},
        "overall": {},
    }
    job_one_state = _accumulate_retry_state({}, analysis, report)
    prompt_two = enforce_retry_constraints(
        "Face angle: turn the face to a three-quarter view.\n"
        "Use the original natural three-quarter body turn for the abaya.\n"
        "Pose: arms crossed at chest level.",
        job_one_state,
    )
    prompt_three = enforce_retry_constraints(prompt_two, job_one_state)

    assert "Face angle: turn the face" not in prompt_two
    assert "three-quarter body turn for the abaya" in prompt_two
    assert "arms crossed at chest level" not in prompt_two
    assert "three-quarter body turn for the abaya" in prompt_three
    assert "Do not turn the face or head" in prompt_three
    job_two_state = _accumulate_retry_state({}, analysis, {"overall": {}})
    assert not job_two_state
    fresh_job_prompt = enforce_retry_constraints(
        "Face angle: prefer a three-quarter view.\n"
        "Body orientation: three-quarter turn.", job_two_state
    )
    assert "Face angle: prefer a three-quarter view." in fresh_job_prompt
    assert "Body orientation: three-quarter turn." in fresh_job_prompt


def test_invalid_relaxed_pose_reason_does_not_establish_retry_fallback():
    from pipeline import _accumulate_retry_state

    report = {"pose": {"type": "relaxed_arms", "pass": True,
                       "fallback_reason": "because it looks better"}, "overall": {}}
    assert _accumulate_retry_state({}, {}, report) == {}


def test_retry_state_is_job_local():
    from pipeline import _accumulate_retry_state

    analysis = {"photo_quality": {
        "face_angle": "frontal", "face_visible": True, "resolution_sufficient": True
    }}
    report = {"pose": {"type": "relaxed_arms", "pass": True,
                       "fallback_reason": "identity_or_attire_preservation"}, "overall": {}}
    job_one = _accumulate_retry_state({}, analysis, report)
    job_two = {}
    assert job_one and not job_two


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


def test_image_api_observability_reports_requested_rejected_and_successful_parameters(
    tmp_path, monkeypatch, capsys
):
    import stages.image_generator as stage_image

    fakes.Script.load({"images": [{"png": 9}]})
    monkeypatch.setattr(stage_image, "OpenAI", fakes.FakeOpenAI)
    source = tmp_path / "source.jpg"
    source.write_bytes(make_photo())

    stage_image.ImageGenerator(output_dir=str(tmp_path)).generate("studio prompt", str(source))
    output = capsys.readouterr().out
    assert "Requested params:" in output and "input_fidelity=high" in output
    assert "API rejected requested input_fidelity" in output
    assert "Successful API request:" in output
    assert "input_fidelity=omitted" in output and "fallback_used=True" in output
    assert "returned_dimensions=1536x1024" in output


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
