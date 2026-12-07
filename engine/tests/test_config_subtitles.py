"""CGL-148: the subtitle length limits are set or turned off in the config file, a config that
leaves them alone keeps its hash, and `coglossa doctor` refuses nonsense values in plain words."""

import pytest
import yaml
from pydantic import ValidationError

from coglossa.config import CoglossaConfig, SubtitlesConfig, config_hash
from coglossa.doctor import run_doctor
from coglossa.schema import CheckStatus
from tests.conftest import BASE_CONFIG


def _cfg(subtitles=None) -> CoglossaConfig:
    data = dict(BASE_CONFIG)
    if subtitles is not None:
        data["subtitles"] = subtitles
    return CoglossaConfig.model_validate(data)


def test_the_limits_default_to_netflixs_and_a_wide_character_counts_twice():
    limits = _cfg().subtitles
    assert limits == SubtitlesConfig(
        max_chars_per_line=42, max_lines=2, max_chars_per_second=20, wide_char_width=2
    )
    assert _cfg(subtitles={}).subtitles == limits  # an empty section, or `subtitles:` alone
    assert CoglossaConfig.model_validate({**BASE_CONFIG, "subtitles": None}).subtitles == limits


def test_each_limit_can_be_set_or_turned_off():
    limits = _cfg(
        subtitles={
            "max_chars_per_line": 37,
            "max_lines": False,
            "max_chars_per_second": 17.5,
            "wide_char_width": 1,
        }
    ).subtitles
    assert (limits.max_chars_per_line, limits.max_lines) == (37, None)
    assert (limits.max_chars_per_second, limits.wide_char_width) == (17.5, 1)
    off = _cfg(subtitles={"max_chars_per_line": None, "max_chars_per_second": False}).subtitles
    assert (off.max_chars_per_line, off.max_lines, off.max_chars_per_second) == (None, 2, None)


def test_a_config_that_leaves_the_limits_alone_keeps_its_hash_and_snapshot():
    # the hash of the test config from before the limits existed (test_config.py pins it too)
    assert config_hash(_cfg()) == "dfc0dcacda21530e"
    spelled_out = _cfg(
        subtitles={
            "max_chars_per_line": 42,
            "max_lines": 2,
            "max_chars_per_second": 20,
            "wide_char_width": 2,
        }
    )
    assert config_hash(spelled_out) == config_hash(_cfg())
    assert "subtitles" not in _cfg().model_dump(mode="json")
    changed = _cfg(subtitles={"max_lines": 3})
    assert config_hash(changed) != config_hash(_cfg())
    # a run's snapshot keeps its limits
    assert CoglossaConfig.model_validate(changed.model_dump(mode="json")) == changed


@pytest.mark.parametrize(
    ("setting", "value", "message"),
    [
        (
            "max_chars_per_line",
            0,
            "must be a whole number of characters, 1 or more, or false to turn this check off; "
            "it is 0",
        ),
        (
            "max_chars_per_line",
            40.5,
            "must be a whole number of characters, 1 or more, or false to turn this check off; "
            "it is 40.5",
        ),
        (
            "max_lines",
            "two",
            "must be a whole number of lines, 1 or more, or false to turn this check off; "
            "it is 'two'",
        ),
        (
            "max_lines",
            True,
            "must be a whole number of lines, 1 or more, or false to turn this check off; "
            "it is True",
        ),
        (
            "max_chars_per_second",
            -3,
            "must be a number of characters a second above 0, such as 17 or 20, or false to "
            "turn this check off; it is -3",
        ),
        (
            "max_chars_per_second",
            float("inf"),
            "must be a number of characters a second above 0, such as 17 or 20, or false to "
            "turn this check off; it is inf",
        ),
        (
            "wide_char_width",
            0.5,
            "must be how many characters one wide character counts as, from 1 to 4, such as 2; "
            "it is 0.5",
        ),
        (
            "wide_char_width",
            None,
            "must be how many characters one wide character counts as, from 1 to 4, such as 2; "
            "it can't be turned off",
        ),
    ],
)
def test_nonsense_values_are_refused_in_plain_words(setting, value, message):
    with pytest.raises(ValidationError) as e:
        _cfg(subtitles={setting: value})
    [error] = e.value.errors()
    assert error["loc"] == ("subtitles", setting)
    assert error["msg"] == message


def test_an_unknown_subtitle_setting_is_refused():
    with pytest.raises(ValidationError):
        _cfg(subtitles={"max_characters": 40})


async def test_doctor_refuses_a_nonsense_limit_in_plain_words(tmp_path):
    path = tmp_path / "coglossa.yaml"
    path.write_text(
        yaml.safe_dump({**BASE_CONFIG, "subtitles": {"max_lines": 0}}), encoding="utf-8"
    )
    report = await run_doctor(path)
    [check] = report.checks
    assert check.name == "config" and check.status is CheckStatus.FAIL
    assert check.message == (
        f"{path}: subtitles.max_lines: must be a whole number of lines, 1 or more, or false to "
        "turn this check off; it is 0"
    )
