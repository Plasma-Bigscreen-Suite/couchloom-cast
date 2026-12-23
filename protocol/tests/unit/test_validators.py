"""Edge cases of the validators: the schema building blocks, the link checks and the optional
fields of each ref type."""

from __future__ import annotations

import pytest

from couchloom_protocol import schemas as S
from couchloom_protocol.media import MediaError, is_signed_url, media_key, url_problem, validate_ref
from couchloom_protocol.ports import Availability, PlayerInfo


def test_schema_is_an_interface():
    with pytest.raises(TypeError):
        S.Schema()

    class Half(S.Schema):
        def validate(self, value, path="$"):
            return value

    with pytest.raises(TypeError):
        Half()


def test_str_refuses_control_characters():
    with pytest.raises(S.SchemaError) as error:
        S.Str(20).validate("Living\x07Room", "$.name")
    assert error.value.path == "$.name" and error.value.message == "must not contain control characters"
    assert S.Str(20).validate("Living\tRoom\n") == "Living\tRoom\n"


def test_array_json_names_min_items_only_when_set():
    assert S.Arr(S.Bool(), 5, 1).json() == {
        "type": "array",
        "items": {"type": "boolean"},
        "maxItems": 5,
        "minItems": 1,
    }
    assert "minItems" not in S.Arr(S.Bool(), 5).json()


def test_free_form_map_keys():
    schema = S.Obj(values=S.Bool())
    assert schema.validate({"Living Room TV": True}) == {"Living Room TV": True}
    with pytest.raises(S.SchemaError) as error:
        schema.validate({"k" * 65: True}, "$.flags")
    assert error.value.path == "$.flags" and error.value.message == "has an invalid key"
    with pytest.raises(S.SchemaError, match="invalid key"):
        schema.validate({1: True})


def test_media_with_a_bad_ref_names_the_ref_path():
    with pytest.raises(S.SchemaError) as error:
        S.MEDIA.validate({"type": "movie", "ref": {"imdb_id": "not an id"}}, "$.item.media")
    assert error.value.path == "$.item.media.ref"
    ok = {"type": "movie", "ref": {"imdb_id": "tt9000002"}, "title": "Alpine Light"}
    assert S.MEDIA.validate(ok) == ok


@pytest.mark.parametrize(
    ("url", "problem"),
    [
        ("https://cast.home.example:0/x", "The link has an invalid port"),
        ("https://cast.home.example:99999/x", "The link is not a valid web address"),
        ("https://[::1/x", "The link is not a valid web address"),
        ("https://cast.home.example:8443/x", None),
    ],
)
def test_url_ports(url, problem):
    assert url_problem(url) == problem


def test_an_unparsable_url_counts_as_signed():
    assert is_signed_url("https://[::1/x?token=a") is True
    assert is_signed_url("https://cast.home.example/x?t=1") is False


@pytest.mark.parametrize(
    ("media_type", "ref"),
    [
        ("youtube_playlist", {"playlist_id": "PLabc"}),
        ("youtube_playlist", {"playlist_id": "PLabc", "video_id": "dQw4w9WgXcQ"}),
        ("episode", {"series_id": "tt0944947", "video_id": "tt0944947:1:2"}),
        ("immich_assets", {"asset_ids": ["a-1"]}),
    ],
)
def test_optional_ref_fields_stay_absent(media_type, ref):
    assert validate_ref(media_type, ref) == ref


def test_a_music_search_is_its_words():
    assert validate_ref("music_search", {"query": " June Vale Violet Hour "}) == {
        "query": "June Vale Violet Hour"
    }
    assert media_key("music_search", {"query": "June Vale"}) == "June Vale"
    for query in ("", "   ", None):
        with pytest.raises(MediaError, match=r"ref\.query must"):
            validate_ref("music_search", {"query": query})


@pytest.mark.parametrize(
    ("installed", "reachable", "state"),
    [(False, False, "missing"), (True, False, "unreachable"), (True, True, "ready")],
)
def test_availability_of_an_adapter_that_does_not_state_it(installed, reachable, state):
    info = PlayerInfo("stremio", "Stremio TV", installed, reachable, ("movie",), note="Why")
    assert info.available().state == state and info.available("movie").note == "Why"
    assert info.available().usable is (state == "ready")


def test_availability_by_media_type_wins():
    closed, missing = Availability("launchable"), Availability("uncontrollable", "Not connected")
    info = PlayerInfo(
        "couchside",
        "Couchside",
        True,
        True,
        ("music_track", "music_search"),
        availability=closed,
        per_type={"music_track": missing},
    )
    assert info.available("music_track") is missing and info.available("music_search") is closed
    assert info.available() is closed
