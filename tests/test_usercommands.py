"""Slash commands that are messages: the person's own, the project's (when trusted), skills, /init and /review."""
from __future__ import annotations

from umivo import usercommands
from umivo.runtime import auth


def test_commands_come_from_files_skills_and_umivo_and_expand_with_their_arguments(tmp_path, isolated_home):
    mine = auth.home() / "commands"
    mine.mkdir(parents=True)
    (mine / "fix-issue.md").write_text("---\ndescription: fix a GitHub issue\n---\nFix issue $ARGUMENTS, with a test.")
    (mine / "Bad Name.md").write_text("ignored")
    project = tmp_path / "proj"
    (project / ".umivo" / "commands").mkdir(parents=True)
    (project / ".umivo" / "commands" / "fix-issue.md").write_text("# The project's own\nFix it the project's way.")
    (project / ".agents" / "skills" / "deploy").mkdir(parents=True)
    (project / ".agents" / "skills" / "deploy" / "SKILL.md").write_text(
        "---\nname: deploy\ndescription: ship it\n---\nsteps")

    names = {c["name"]: c for c in usercommands.available(project, project=True, taken=["/review"])}
    assert set(names) == {"init", "fix-issue", "deploy"}                     # /review is taken; a bad name is not
    assert names["fix-issue"]["description"] == "The project's own"          # the project's replaces the person's
    expected = "# The project's own\nFix it the project's way.\n\n42"
    assert usercommands.expand(project, "/fix-issue 42", project=True) == expected
    assert usercommands.expand(project, "/fix-issue 42", project=False) == "Fix issue 42, with a test."
    deploy_skill = project / ".agents" / "skills" / "deploy" / "SKILL.md"
    invoked = usercommands.expand(project, "/deploy staging", project=True)
    assert invoked is not None and invoked.startswith('<invoked_skill name="deploy" ')
    assert f"Path: {deploy_skill}\nDescription: ship it\nInstructions:\nsteps" in invoked
    assert invoked.endswith("</invoked_skill>\n\n/deploy staging")
    assert usercommands.expand(project, "/deploy", project=False) is None   # an untrusted folder's skills stay out
    assert usercommands.expand(project, "/init", project=False).startswith("Look through this repository")
    assert "Do not change any file." in usercommands.expand(project, "/review", project=False)
    assert usercommands.expand(project, "/nothing here", project=False) is None


def test_arguments_may_follow_a_newline_or_a_tab(tmp_path, isolated_home):
    for sep in ("\n", "\t", "  \n"):
        assert usercommands.expand(tmp_path, f"/review{sep}check auth", project=False).endswith("\n\ncheck auth")
