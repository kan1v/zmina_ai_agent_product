"""Не даёт Claude закончить работу, пока изменённый код не проверен.

Claude Code запускает этот файл на трёх событиях:
- SubagentStart: проверяющий начал. Запоминаем, какой код он увидит.
- SubagentStop: проверяющий закончил. Проверенными считаются только файлы, которые он открыл.
- Stop: Claude хочет закончить ответ. Сравниваем код с проверенным.

Что проверено, хранится в .claude/review-state.json (в git не попадает).
"""

import fcntl
import hashlib
import json
import os
import signal
import subprocess
import sys
from pathlib import Path
from time import monotonic

REVIEWERS = ("tester", "security")

CODE = (
    "backend",
    "frontend",
    "compose.yaml",
    ".github",
    ".env.example",
    ".gitignore",
    ".claude/hooks",
    ".claude/settings.json",
)
NOT_CODE = (".md",)
NO_NEED_TO_READ = (".lock", ".mako", ".python-version")  # создают программы, смотреть нечего

CHECKS = {
    "стиль": ["uv", "run", "-q", "ruff", "check", "."],
    "формат": ["uv", "run", "-q", "ruff", "format", "--check", "."],
    "типы": ["uv", "run", "-q", "mypy"],
    "тесты": ["uv", "run", "-q", "pytest", "-q"],
    "тесты hook": ["uv", "run", "-q", "pytest", "-q", "-c", "/dev/null", "../.claude/hooks"],
}
# Вместе на все проверки. Меньше лимита Stop в settings.json (240 с): иначе Claude Code
# остановил бы сам скрипт, и код молча остался бы непроверенным.
CHECKS_SECONDS = 210
MAX_FILES_IN_MESSAGE = 40
EMPTY = hashlib.sha256(b"").hexdigest()


def snapshot(root):
    """Файл -> хеш содержимого для всего кода проекта, включая ещё не добавленный в git."""
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", *CODE],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return {
        name: hashlib.sha256((root / name).read_bytes()).hexdigest()
        for name in sorted(set(listed.split("\0")))
        if name and not name.endswith(NOT_CODE) and (root / name).is_file()
    }


def changed_files(before, after):
    return {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)}


def files_read(transcript, root):
    """Какие файлы субагент действительно прочитал. Отказ в доступе чтением не считается."""
    asked, read = {}, set()
    try:
        lines = Path(transcript).read_text().splitlines()
    except OSError:
        return read
    for line in lines:
        content = (json.loads(line).get("message") or {}).get("content")
        for block in content if isinstance(content, list) else []:
            if block.get("type") == "tool_use" and block.get("name") == "Read":
                asked[block["id"]] = block["input"].get("file_path", "")
            elif block.get("type") == "tool_result" and not block.get("is_error"):
                if path := asked.get(block["tool_use_id"]):
                    read.add(os.path.relpath(os.path.realpath(path), os.path.realpath(root)))
    return read


def after_review(before, seen, read):
    """Что теперь проверено: старое плюс прочитанное. Непрочитанный код остаётся непроверенным."""
    if not read:
        return before
    result = dict(before)
    for name in changed_files(before, seen):
        if name not in seen:
            result.pop(name)  # файл удалён
        elif name in read or name.endswith(NO_NEED_TO_READ) or seen[name] == EMPTY:
            result[name] = seen[name]
    return result


def run_checks(root):
    """Запускает проверки по очереди, чтобы не греть ноутбук. Возвращает текст ошибок."""

    deadline = monotonic() + CHECKS_SECONDS

    def run(check):
        name, command = check
        try:
            process = subprocess.Popen(
                command,
                cwd=root / "backend",
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                start_new_session=True,
            )
        except OSError as error:
            return f"[{name}] не запустилось: {error}"
        try:
            output, _ = process.communicate(timeout=max(0, deadline - monotonic()))
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)  # uv запускает ещё один процесс, нужны оба
            process.wait()
            return f"[{name}] не успело: на все проверки {CHECKS_SECONDS} с"
        if process.returncode == 0:
            return None
        return f"[{name}] ошибка:\n{output.strip()[-1500:]}"

    return [problem for check in CHECKS.items() if (problem := run(check))]


def on_stop(event, root, state):
    code = snapshot(root)
    changed = {
        agent: files
        for agent in REVIEWERS
        if (files := changed_files(state["reviewed"].get(agent, {}), code))
    }
    if not changed and state.get("checked") == code:
        return None

    running = {task.get("agent_type") for task in event.get("background_tasks") or []}
    if running & set(REVIEWERS):
        return None  # отчёт ещё готовится, Claude продолжит, когда он придёт

    problems = []
    if state.get("checked") != code:
        problems = run_checks(root)
        if not problems:
            state["checked"] = code
    if changed:
        files = sorted(set().union(*changed.values()))
        listed = "\n".join(f"- {name}" for name in files[:MAX_FILES_IN_MESSAGE])
        if len(files) > MAX_FILES_IN_MESSAGE:
            listed += f"\n- и ещё {len(files) - MAX_FILES_IN_MESSAGE}"
        problems.append(
            f"Код не проверен субагентами: {', '.join(changed)}. Определи уровень правки "
            "(низкий, средний, высокий — по CLAUDE.md). Запусти их одновременно, передай каждому "
            "уровень, список файлов, что изменилось и шаг плана. Каждое замечание проверь сам: "
            f"верное исправь, с неверным не соглашайся и объясни почему.\nФайлы:\n{listed}"
        )
    if not problems:
        return None

    # Одно напоминание на один и тот же код. Дальше не держим, но говорим пользователю:
    # если проверяющие недоступны, вечная блокировка хуже честного предупреждения.
    session = event.get("session_id", "")
    already_reminded = state["reminded"].get(session) == code
    state["reminded"] = {session: code}
    if event.get("stop_hook_active") and already_reminded:
        return {"systemMessage": "Работа закончена без полной проверки.\n" + "\n".join(problems)}
    return {"decision": "block", "reason": "\n\n".join(problems)}


def handle(event, root):
    folder = root / ".claude"
    with open(folder / "review-state.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # проверяющие заканчивают почти одновременно
        path = folder / "review-state.json"
        try:
            state = json.loads(path.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            state = {}  # не знаем, что проверено, значит, не проверено ничего
        for key in ("started", "reviewed", "reminded"):
            state.setdefault(key, {})

        name, agent = event["hook_event_name"], event.get("agent_type")
        answer = None
        if name == "Stop":
            answer = on_stop(event, root, state)
        elif agent in REVIEWERS and name == "SubagentStart":
            state["started"][event["agent_id"]] = snapshot(root)
        elif agent in REVIEWERS and name == "SubagentStop":
            seen = state["started"].pop(event["agent_id"], None)
            if seen is not None:
                read = files_read(event.get("agent_transcript_path", ""), root)
                state["reviewed"][agent] = after_review(
                    state["reviewed"].get(agent, {}), seen, read
                )

        path.write_text(json.dumps(state))
        return answer


if __name__ == "__main__":
    event = json.load(sys.stdin)
    try:
        answer = handle(event, Path(os.environ["CLAUDE_PROJECT_DIR"]))
    except Exception as error:
        if event["hook_event_name"] != "Stop":
            raise
        # Упавший hook Claude Code пропускает молча, поэтому сообщаем сами.
        text = f"Проверка кода не сработала: {error!r}. Почини .claude/hooks/review_gate.py"
        if event.get("stop_hook_active"):
            answer = {"systemMessage": text}
        else:
            answer = {"decision": "block", "reason": text}
    if answer:
        print(json.dumps(answer, ensure_ascii=False))
