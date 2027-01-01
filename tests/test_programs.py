"""Borrowed command-line programs: no shell, no keyboard, and every file they make is handed over."""

import dataclasses
import json
import sys
from pathlib import Path

import pytest

from resourceful import registry
from resourceful.borrowed import catalogue, programs
from resourceful.cli import main
from resourceful.registry import NotAllowed, ResourceError, use
from resourceful.server import _card

TOOL = catalogue.Tool(
    name="cheese", kind="npm", category="Documents", about="Prints cheese.", author="Ann",
    source="https://example.com/cheese", version="1.0.0", integrity="sha512-abc", command="cheese",
    license="Apache-2.0", example=("make", "out.txt"),
)  # fmt: skip


@pytest.fixture
def tool(tmp_path, monkeypatch):
    monkeypatch.setenv("RESOURCEFUL_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("RESOURCEFUL_DIR", str(tmp_path / "out"))
    monkeypatch.setattr(catalogue, "all_tools", lambda: {TOOL.name: TOOL})
    registry._indexed.cache_clear()
    TOOL.folder.mkdir(parents=True)
    command = [sys.executable, str(Path(__file__).with_name("fake_program.py"))]
    (TOOL.folder / "ready.json").write_text(json.dumps(command))
    catalogue.allow(TOOL)
    yield TOOL
    registry._indexed.cache_clear()


def test_nothing_runs_until_the_user_agrees(tool):
    catalogue.forget(tool)
    with pytest.raises(NotAllowed):
        use("cheese", {"args": ["make", "out.txt"]})
    assert "Apache-2.0 licensed" in catalogue.question(tool)


def test_without_params_it_explains_itself(tool):
    shown = use("cheese")
    assert shown["help"] == "Usage: cheese [options]"
    assert '{"args": ["make", "out.txt"]}' in shown["next"]
    assert _card(tool)["params, for example"] == {"args": ("make", "out.txt")}


def test_the_files_it_makes_are_handed_over(tool, tmp_path):
    made = use("cheese", {"args": ["make", "deep/out.txt"]})
    assert [Path(f).as_posix() for f in made["files"]] == ["deep/out.txt"]
    assert (Path(made["folder"]) / "deep/out.txt").read_text() == "cheese"
    (tmp_path / "mine").mkdir()
    (tmp_path / "mine/old.txt").write_text("kept")
    made = use("cheese", {"args": ["make", "new.txt"], "folder": str(tmp_path / "mine")})
    assert made["files"] == ["new.txt"]


def test_nothing_is_left_behind_when_it_only_talks(tool, tmp_path):
    assert use("cheese", {"input": "brie\n"}) == {"text": "BRIE\n"}
    assert list((tmp_path / "out").iterdir()) == []


def test_no_shell_reads_the_words(tool):
    words = ["a b", "$(touch x)", "; rm -rf y", "*", 3]
    assert json.loads(use("cheese", {"args": ["echo", *words]})["text"]) == [str(w) for w in words]
    assert json.loads(use("cheese", {"args": "echo 'a b' c"})["text"])[-1] == "c"


def test_it_sees_none_of_the_users_secrets(tool, monkeypatch):
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "private")
    assert "private" not in use("cheese", {"args": ["environment"]})["text"]


def test_finding_problems_is_not_a_failure(tool):
    found = use("cheese", {"args": ["check"]})
    assert found == {"text": "line 3: too much cheese\n", "exit_code": 1}
    with pytest.raises(ResourceError, match="cheese failed: out of cheese"):
        use("cheese", {"args": ["fail"]})


def test_long_answers_go_to_a_file(tool):
    long = use("cheese", {"args": ["long"]})
    assert len(long["text"]) == programs.INLINE_LIMIT
    assert len(Path(long["file"]).read_text()) > 90_000


def test_it_is_stopped_when_it_never_finishes(tool, monkeypatch):
    monkeypatch.setattr(programs, "LONGEST", 1)
    with pytest.raises(ResourceError, match="stopped after 1 seconds"):
        use("cheese", {"args": ["sleep"]})


def test_wrong_params_are_explained(tool):
    for wrong in ({"file": "a"}, {"args": {"a": 1}}, {"args": [["a"]]}):
        with pytest.raises(ResourceError, match=r"takes args \(a list"):
            use("cheese", wrong)
    with pytest.raises(ResourceError, match="has no functions"):
        use("cheese/make")


def test_what_is_missing_is_named_before_it_starts(tool):
    needy = dataclasses.replace(tool, needs=("no-such-program",))
    with pytest.raises(ResourceError, match="needs no-such-program, which this computer"):
        programs.run(needy, ["x"], {"args": ["a"]}, {})


def test_it_finds_our_ffmpeg(tool):
    more = programs._helpers(dataclasses.replace(tool, needs=("ffmpeg",)), {"PATH": ""})
    assert list(Path(more["PATH"].rstrip(":;")).glob("ffmpeg*"))


def test_the_command_line_runs_them_too(tool, capsys):
    assert not main(["use", "cheese", "args=echo one two"])
    assert json.loads(json.loads(capsys.readouterr().out)["text"]) == ["one", "two"]
    assert not main(["use", "cheese", 'args=["echo", "one two"]'])
    assert json.loads(json.loads(capsys.readouterr().out)["text"]) == ["one two"]
