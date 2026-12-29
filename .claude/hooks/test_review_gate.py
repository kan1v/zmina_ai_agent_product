"""Запуск: cd backend && uv run pytest ../.claude/hooks -c /dev/null"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import review_gate


@pytest.fixture
def repo(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "backend").mkdir()
    (tmp_path / ".claude").mkdir()
    (tmp_path / "backend/a.py").write_text("a = 1\n")
    monkeypatch.setattr(review_gate, "CHECKS", {"ok": ["true"]})
    return tmp_path


def stop(repo, active=False, tasks=()):
    event = {
        "hook_event_name": "Stop",
        "session_id": "s",
        "stop_hook_active": active,
        "background_tasks": list(tasks),
    }
    return review_gate.handle(event, repo)


def transcript(repo, files, denied=False):
    """Журнал субагента в том виде, в каком его пишет Claude Code."""
    lines = []
    for number, name in enumerate(files):
        call = {"type": "tool_use", "id": f"t{number}", "name": "Read"}
        call["input"] = {"file_path": str(repo / name)}
        result = {"type": "tool_result", "tool_use_id": f"t{number}", "is_error": denied}
        lines += [{"message": {"content": [call]}}, {"message": {"content": [result]}}]
    path = repo / ".claude/transcript.jsonl"
    path.write_text("\n".join(json.dumps(line) for line in lines))
    return str(path)


def review(repo, agent, during=lambda: None, files=None, denied=False):
    files = list(review_gate.snapshot(repo)) if files is None else files
    event = {"session_id": "s", "agent_id": f"id-{agent}", "agent_type": agent}
    review_gate.handle({**event, "hook_event_name": "SubagentStart"}, repo)
    during()
    event["agent_transcript_path"] = transcript(repo, files, denied)
    review_gate.handle({**event, "hook_event_name": "SubagentStop"}, repo)


def review_all(repo):
    for agent in review_gate.REVIEWERS:
        review(repo, agent)


def test_unreviewed_code_blocks_and_names_files_and_reviewers(repo):
    answer = stop(repo)
    assert answer["decision"] == "block"
    for expected in ("tester", "security", "backend/a.py", "уровень"):
        assert expected in answer["reason"]


def test_reviewed_code_passes(repo):
    review_all(repo)
    assert stop(repo) is None


def test_one_reviewer_is_not_enough(repo):
    review(repo, "tester")
    reason = stop(repo)["reason"]
    assert "security" in reason and "tester" not in reason


def test_only_files_changed_since_the_review_are_listed(repo):
    review_all(repo)
    (repo / "backend/b.py").write_text("b = 1\n")
    reason = stop(repo)["reason"]
    assert "backend/b.py" in reason and "backend/a.py" not in reason


def test_deleted_file_counts_as_a_change(repo):
    review_all(repo)
    (repo / "backend/a.py").unlink()
    assert "backend/a.py" in stop(repo)["reason"]


def test_code_changed_during_the_review_is_not_reviewed(repo):
    review(repo, "tester", during=lambda: (repo / "backend/a.py").write_text("a = 2\n"))
    review(repo, "security")
    reason = stop(repo)["reason"]
    assert "tester" in reason and "security" not in reason


def test_documents_do_not_need_a_review(repo):
    review_all(repo)
    (repo / "docs").mkdir()
    (repo / "docs/plan.md").write_text("план")
    (repo / "backend/README.md").write_text("текст")
    assert stop(repo) is None


def test_waits_for_reviewers_running_in_background(repo):
    tasks = [{"type": "subagent", "agent_type": name} for name in review_gate.REVIEWERS]
    assert stop(repo, tasks=tasks) is None


def test_failed_check_blocks_even_reviewed_code(repo, monkeypatch):
    review_all(repo)
    monkeypatch.setattr(review_gate, "CHECKS", {"тесты": ["sh", "-c", "echo зламано; exit 1"]})
    answer = stop(repo)
    assert answer["decision"] == "block" and "зламано" in answer["reason"]


def test_second_stop_with_the_same_code_warns_instead_of_looping(repo):
    stop(repo)
    answer = stop(repo, active=True)
    assert "decision" not in answer and "tester" in answer["systemMessage"]


def test_new_turn_reminds_again(repo):
    stop(repo)
    assert stop(repo, active=False)["decision"] == "block"


def test_other_agents_do_not_count_as_a_review(repo):
    review(repo, "Explore")
    assert stop(repo)["decision"] == "block"


def test_reviewer_who_was_denied_access_does_not_count(repo):
    for agent in review_gate.REVIEWERS:
        review(repo, agent, denied=True)
    assert stop(repo)["decision"] == "block"


def test_review_without_a_transcript_does_not_count(repo):
    for agent in review_gate.REVIEWERS:
        event = {"agent_id": agent, "agent_type": agent, "agent_transcript_path": "/немає"}
        review_gate.handle({**event, "hook_event_name": "SubagentStart"}, repo)
        review_gate.handle({**event, "hook_event_name": "SubagentStop"}, repo)
    assert stop(repo)["decision"] == "block"


@pytest.mark.parametrize("name", ["backend/b.py", ".gitignore", ".claude/settings.json"])
def test_unread_code_stays_unreviewed(repo, name):
    (repo / name).write_text("b: 1\n")
    for agent in review_gate.REVIEWERS:
        review(repo, agent, files=["backend/a.py"])
    reason = stop(repo)["reason"]
    assert name in reason and "backend/a.py" not in reason


def test_empty_and_service_files_need_not_be_opened(repo):
    (repo / "backend/__init__.py").write_text("")
    (repo / "backend/uv.lock").write_text("version = 1\n")
    for agent in review_gate.REVIEWERS:
        review(repo, agent, files=["backend/a.py"])
    assert stop(repo) is None


def test_deleting_a_file_can_be_reviewed(repo):
    (repo / "backend/b.py").write_text("b = 1\n")
    review_all(repo)
    (repo / "backend/b.py").unlink()
    review_all(repo)
    assert stop(repo) is None


def test_broken_state_file_means_nothing_is_reviewed(repo):
    review_all(repo)
    (repo / ".claude/review-state.json").write_text('{"reviewed": ')
    assert stop(repo)["decision"] == "block"


def test_hanging_check_is_killed_with_its_children(repo, monkeypatch):
    child = repo / "child"
    hanging = ["sh", "-c", f"sleep 5 & echo $! > '{child}'; wait"]
    monkeypatch.setattr(review_gate, "CHECKS", {"довга": hanging})
    monkeypatch.setattr(review_gate, "CHECKS_SECONDS", 0.5)
    assert "[довга]" in stop(repo)["reason"]
    with pytest.raises(ProcessLookupError):
        for _ in range(40):  # до двух секунд: система убирает убитый процесс не мгновенно
            os.kill(int(child.read_text()), 0)
            time.sleep(0.05)


def test_checks_share_one_time_limit(repo, monkeypatch):
    """Иначе вместе они не уложатся в лимит самого hook, и код останется непроверенным."""
    monkeypatch.setattr(review_gate, "CHECKS", {name: ["sleep", "5"] for name in ("1", "2", "3")})
    monkeypatch.setattr(review_gate, "CHECKS_SECONDS", 0.5)
    started = time.monotonic()
    reason = stop(repo)["reason"]
    assert time.monotonic() - started < 1
    assert all(f"[{name}] не успело" in reason for name in ("1", "2", "3"))


@pytest.mark.parametrize(("active", "field"), [(False, "reason"), (True, "systemMessage")])
def test_crash_is_reported_instead_of_silently_letting_go(tmp_path, active, field):
    event = {"hook_event_name": "Stop", "stop_hook_active": active}
    (tmp_path / ".claude").mkdir()  # тут немає git, тому скрипт впаде
    result = subprocess.run(
        [sys.executable, review_gate.__file__],
        input=json.dumps(event),
        env={"CLAUDE_PROJECT_DIR": str(tmp_path), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
    )
    assert "не сработала" in json.loads(result.stdout)[field]
