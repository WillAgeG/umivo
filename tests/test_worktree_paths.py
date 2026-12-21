"""Worktree paths use Git's NUL-delimited format, not its C-style quoted display (with fallback for Git < 2.36)."""
from __future__ import annotations

import pytest

from test_gitflow import git, repo
from umivo import gitflow, workbench


@pytest.mark.parametrize("name", ['quoted"project', "tab\tproject", "line\nproject", "Проект"])
def test_worktree_locations_preserve_literal_directory_names(tmp_path, name):
    root = tmp_path / name
    root.mkdir()
    repo(root)
    linked = tmp_path / (name + "-linked")
    git(root, "worktree", "add", "-b", "task", str(linked))
    assert gitflow.main_worktree(root) == root.resolve()
    assert gitflow.main_worktree(linked) == root.resolve()
    assert {item["worktree"] for item in workbench.git_status(root)["worktrees"]} == {str(root.resolve()), str(linked.resolve())}


def test_worktree_falls_back_when_git_does_not_support_porcelain_z(tmp_path, monkeypatch):
    root = tmp_path / "plain"
    root.mkdir()
    repo(root)
    real_git = workbench.git

    def no_z(cwd, *args, **kw):
        if args == ("worktree", "list", "--porcelain", "-z"):
            raise workbench.WorkbenchError("unknown switch `z'")
        return real_git(cwd, *args, **kw)

    monkeypatch.setattr(workbench, "git", no_z)
    monkeypatch.setattr(gitflow, "git", no_z)
    assert gitflow.main_worktree(root) == root.resolve()
    assert {item["worktree"] for item in workbench.git_status(root)["worktrees"]} == {str(root.resolve())}
