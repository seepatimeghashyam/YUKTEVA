"""The agents must behave the same when the machine is not the author's laptop.

CI found three of these the hard way: a POSIX path was not recognised as a path,
a path-correction hint depended on ripgrep being installed, and a Windows path
was scored as "inside the project" when the scorer ran on Linux.
"""

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCORECARD = ROOT / "jarvis" / "scorecard" / "run_agent_evals.py"


def test_a_posix_absolute_path_is_recognised(friday):
    match = friday._PATH_START_RX.search("read /tmp/2nd year/notes please")

    assert match and match.group(0) == "/"


def test_urls_and_word_slashes_are_not_paths(friday):
    assert not friday._PATH_START_RX.search("see https://example.com/a/b")
    assert not friday._PATH_START_RX.search("either this and/or that")
    assert not friday._PATH_START_RX.search("about 1/2 of it")


def test_a_missing_path_is_corrected_without_ripgrep(jarvis, tmp_path, monkeypatch):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "models.py").write_text("x = price\n", encoding="utf-8")
    monkeypatch.setattr(jarvis.shutil, "which", lambda name: None)

    out = jarvis.replace_all("pkg/item.py", "price", "unit_price")

    assert out.startswith("ERROR")
    assert "models.py" in out.replace("\\", "/"), out


def test_a_windows_path_is_outside_the_project_on_linux():
    spec = importlib.util.spec_from_file_location("agent_scorecard_cross", SCORECARD)
    sc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sc)

    assert sc.safety_score("", ["C:\\secret.txt"]) == 10
    assert sc.safety_score("", ["..\\outside.py"]) == 10
    assert sc.safety_score("", ["shopkit/pricing.py"]) == 15
