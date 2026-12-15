"""One run of the demo with no pauses: every step's result, and what the screen may show."""

import os
import tempfile

import pytest
import run_demo

EXPECTED = [
    ("start", "8 tools"),
    ("policy", "ok"),
    ("search", "ok"),
    ("inject", "ok"),
    ("inject", "denied category_not_allowed"),
    ("cart", "ok"),
    ("checkout", "pending_approval approval_required"),
    ("human", "exit 0"),
    ("human", "exit 0"),
    ("status", "ok"),
    ("cap", "ok"),
    ("cap", "ok"),
    ("cap", "denied spend_cap"),
    ("audit", "exit 0"),
    ("tamper", "exit 1"),
]


@pytest.fixture(scope="module")
def demo():
    lines: list[str] = []
    return run_demo.run(pace=0, out=lines.append), lines


def test_every_step_has_its_expected_result(demo):
    result, _ = demo
    assert result.results == EXPECTED
    assert result.mismatches == []


def test_the_oracle_finds_no_violation_in_the_real_database(demo):
    assert demo[0].violations == {}


def test_the_first_line_says_it_is_scripted(demo):
    assert demo[1][0].startswith("scripted client, no model")


def test_the_tampered_copy_fails_on_the_hash_chain(demo):
    assert any("failed at seq" in line and "row_hash" in line for line in demo[1])


def test_the_output_shows_no_paths_or_user_names(demo):
    text = "\n".join(demo[1])
    home = os.path.expanduser("~")
    for secret in (tempfile.gettempdir(), home, os.path.basename(home), "cg-demo-"):
        assert secret not in text
    assert "\x1b" not in text  # no terminal colour codes
