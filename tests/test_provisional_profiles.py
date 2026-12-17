"""Pending tuner corrections are labelled provisional wherever claude-smart shows them."""

from __future__ import annotations

import pytest

from claude_smart import context_format

records = pytest.importorskip("reflexio.server.services.offline_tuner.profile.records")
domain = pytest.importorskip("reflexio.models.api_schema.domain")


def _profile(profile_id: str, content: str, *, provisional: bool) -> object:
    features = (
        {
            records.PROVISIONAL_PROFILE_FEATURE: records.provisional_profile_marker(
                "00000000-0000-4000-8000-000000000001"
            )
        }
        if provisional
        else {"team": "core"}
    )
    return domain.UserProfile(
        profile_id=profile_id,
        user_id="project-a",
        content=content,
        last_modified_timestamp=0,
        generated_from_request_id="r-1",
        custom_features=features,
    )


def test_the_marker_key_is_the_bundled_backends() -> None:
    # Spelled in two places because the hook must not import the server
    # package; this keeps the copies equal.
    assert (
        context_format.PROVISIONAL_PROFILE_FEATURE
        == records.PROVISIONAL_PROFILE_FEATURE
    )


def test_only_a_marked_profile_is_provisional() -> None:
    assert context_format.is_provisional_profile(
        _profile("p1", "Uses spaces.", provisional=True)
    )
    assert not context_format.is_provisional_profile(
        _profile("p2", "Uses tabs.", provisional=False)
    )
    assert context_format.is_provisional_profile(
        {"custom_features": {"_profile_tuning": {"status": "provisional"}}}
    )
    assert not context_format.is_provisional_profile(
        {"custom_features": {"_profile_tuning": {"status": "confirmed"}}}
    )
    assert not context_format.is_provisional_profile({"custom_features": None})


@pytest.mark.parametrize(
    "render",
    [
        context_format.render_inline_with_registry,
        context_format.render_inline_compact_with_registry,
    ],
    ids=["claude-code-and-opencode", "codex"],
)
def test_injected_context_labels_the_provisional_preference(render) -> None:
    markdown, entries = render(
        project_id="project-a",
        user_playbooks=[],
        agent_playbooks=[],
        profiles=[
            _profile("p1", "Uses spaces.", provisional=True),
            _profile("p2", "Uses tabs.", provisional=False),
        ],
        session_id="s-1",
    )

    label = context_format.PROVISIONAL_LABEL
    assert f"{label}: Uses spaces." in markdown
    assert f"{label}: Uses tabs." not in markdown
    assert "Uses tabs." in markdown
    by_id = {entry["real_id"]: entry for entry in entries}
    assert by_id["p1"].get("provisional") is True
    assert "provisional" not in by_id["p2"]
    # Loading the full text keeps the label.
    assert label in context_format.render_loaded_item(by_id["p1"])
    assert label not in context_format.render_loaded_item(by_id["p2"])


def test_full_render_labels_the_provisional_preference() -> None:
    markdown = context_format.render(
        project_id="project-a",
        user_playbooks=[],
        agent_playbooks=[],
        profiles=[_profile("p1", "Uses spaces.", provisional=True)],
    )

    assert f"{context_format.PROVISIONAL_LABEL}: Uses spaces." in markdown


def test_a_correction_and_its_original_keep_separate_citation_ids(
    session_dir,
) -> None:
    # Two searches in one session each rank one item first: the original,
    # then its pending correction under the same profile_id. Each tag must
    # still load its own text.
    from claude_smart import state

    original = _profile("p-same", "Uses tabs.", provisional=False)
    correction = _profile("p-same", "Uses spaces.", provisional=True)
    shown = {}
    for profile in (original, correction):
        _, entries = context_format.render_inline_with_registry(
            project_id="project-a",
            user_playbooks=[],
            agent_playbooks=[],
            profiles=[profile],
            session_id="s1",
        )
        state.append_injected("s1", entries)
        shown[entries[0]["content"]] = entries[0]["id"]

    assert shown["Uses tabs."] != shown["Uses spaces."]
    registry = state.read_injected("s1")
    assert registry[shown["Uses tabs."]]["content"] == "Uses tabs."
    assert "provisional" not in registry[shown["Uses tabs."]]
    assert registry[shown["Uses spaces."]]["content"] == "Uses spaces."
    # Citations still name the stored preference, not the proposal.
    assert registry[shown["Uses spaces."]]["real_id"] == "p-same"
