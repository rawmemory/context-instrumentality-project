"""Installed wheels live under the same data root as user edits."""

from pathlib import Path

import pytest

from context_hub import curation_rules as rules


def _skill(folder: Path, text: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / "SKILL.md"
    file.write_text(text, encoding="utf-8")
    return file


@pytest.fixture()
def installed(tmp_path, monkeypatch):
    data = tmp_path / "home" / "data"
    pkg = data / "runtime/lib/python3.12/site-packages/context_hub"
    for slug in rules.BUILTIN_SKILL_IDS:
        _skill(pkg / "bundled_skills" / slug, "# Built in\n" + slug)
    _skill(pkg / "agent_assets/context-recall", "# Recall from wheel")
    monkeypatch.setattr(rules, "__file__", str(pkg / "curation_rules.py"))
    return data


@pytest.mark.parametrize("slug", rules.BUILTIN_SKILL_IDS)
def test_wheel_does_not_treat_user_override_as_immutable_default(installed, slug):
    override = _skill(installed / "skills" / slug, "# Personal changes\n" + slug)
    entry = rules.get_skill_entry(slug, installed)
    assert entry["is_user_override"]
    assert Path(entry["source_path"]) == override
    assert rules.get_skill_entry(slug)["raw_markdown"].startswith("# Built in")
    result = rules.reset_builtin_skill(installed, slug)
    assert not result["is_user_override"]
    assert result["raw_markdown"] == "# Built in\n" + slug


def test_wheel_explicit_override_wins_over_parent_files_and_resets(installed):
    outside = installed.parent / "skills"
    for slug in rules.BUILTIN_SKILL_IDS:
        _skill(outside / slug, "# Should never run")
    _skill(installed.parent / "plugins/context-hub/skills/context-recall", "# Wrong instructions")
    assert rules.find_recall_skill_path().read_text() == "# Recall from wheel"
    for lookup in (
        rules.find_cli_skill_path, rules.find_skill_path,
        rules.find_feedback_skill_path, rules.find_knowledge_skill_path,
    ):
        assert lookup(installed).read_text().startswith("# Built in")
    for call in (rules.load_curator_skill, rules.load_knowledge_skill):
        view = call(installed, materialize_user_copy=True)
        assert view["raw_markdown"].startswith("# Built in")
        assert str(view["is_user_override"]).lower() == "false"
    assert rules.save_curator_skill(installed, "# A clear edit\n")["is_user_override"]
    assert rules.reset_curator_skill(installed)["raw_markdown"].startswith("# Built in")


@pytest.mark.parametrize("kind", ["root", "directory", "file", "sibling"])
def test_user_content_cannot_escape_managed_directory(tmp_path, kind):
    data = tmp_path / "data"
    root = data / "skills"
    target = root / "example"
    data.mkdir()
    if kind == "sibling":
        sentinel = _skill(root / "context-curator", "# Do not delete or modify")
        target.symlink_to(sentinel.parent, target_is_directory=True)
    else:
        outside = tmp_path / "separate"
        sentinel = _skill(outside / "example", "# Do not delete or modify")
        if kind == "root":
            root.symlink_to(outside, target_is_directory=True)
        elif kind == "directory":
            root.mkdir()
            target.symlink_to(sentinel.parent, target_is_directory=True)
        else:
            target.mkdir(parents=True)
            (target / "SKILL.md").symlink_to(sentinel)
    assert rules.get_skill_entry("example", data) is None
    assert not any(e["id"] == "example" for e in rules.list_all_skills(data))
    with pytest.raises(ValueError):
        rules.save_skill_entry(data, "example", "# Unintended overwrite")
    with pytest.raises(ValueError):
        rules.delete_custom_skill(data, "example")
    assert sentinel.read_text() == "# Do not delete or modify"


@pytest.mark.parametrize("sid", ["context-curator", "raw-memory-knowledge"])
def test_materialized_and_edited_defaults_never_follow_links(installed, sid):
    outside = installed.parent / "unrelated"
    outside.mkdir()
    root = installed / "skills"
    root.mkdir()
    (root / sid).symlink_to(outside, target_is_directory=True)
    load = rules.load_curator_skill if sid == "context-curator" else rules.load_knowledge_skill
    assert load(installed, materialize_user_copy=True)["raw_markdown"].startswith("# Built in")
    assert not (outside / "SKILL.md").exists()
    sentinel = _skill(outside, "# Never import this file")
    assert load(installed)["raw_markdown"].startswith("# Built in")
    with pytest.raises(ValueError):
        rules.reset_builtin_skill(installed, sid)
    if sid == "context-curator":
        with pytest.raises(ValueError):
            rules.save_curator_skill(installed, "# Do not overwrite")
        with pytest.raises(ValueError):
            rules.reset_curator_skill(installed)
    assert sentinel.read_text() == "# Never import this file"


@pytest.mark.parametrize("fault", ["missing", "modified", "valid"])
def test_release_gate_checks_every_skill_inside_artifact(tmp_path, fault):
    import runpy
    import zipfile

    repo = Path(__file__).resolve().parents[1]
    validate = runpy.run_path(str(repo / "scripts/build_deliverables.py"))["_check_packaged_skills"]
    wheel = tmp_path / "candidate.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        for slug in rules.BUILTIN_SKILL_IDS:
            path = repo / "skills" / slug / "SKILL.md"
            data = path.read_bytes()
            if fault == "modified" and slug == "audio-narrative":
                data += b"\nnot in source"
            archive.writestr(f"context_hub/bundled_skills/{slug}/SKILL.md", data)
        if fault != "missing":
            archive.write(repo / "plugins/context-hub/skills/context-recall/SKILL.md",
                          "context_hub/agent_assets/context-recall/SKILL.md")
    if fault == "valid":
        validate(wheel)
    else:
        with pytest.raises(RuntimeError, match="SKILL.md"):
            validate(wheel)
