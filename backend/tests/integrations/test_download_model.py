import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from app.core.config import BACKEND_DIR
from app.integrations import bge_m3, download_model


@pytest.fixture
def requests(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Запам'ятовує звернення до сховища моделей замість справжнього завантаження."""
    seen: list[dict[str, Any]] = []

    def fake_download(repo: str, **options: Any) -> None:
        seen.append({"repo": repo, **options})
        for file in options["allow_patterns"]:
            path = Path(options["local_dir"]) / file
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()

    monkeypatch.setattr(download_model, "snapshot_download", fake_download)
    return seen


def test_downloads_only_needed_files_of_the_pinned_version(
    tmp_path: Path, requests: list[dict[str, Any]]
) -> None:
    download_model.download(tmp_path)

    assert bge_m3.is_downloaded(tmp_path)
    assert len(requests) == 1
    assert requests[0]["repo"] == "BAAI/bge-m3"
    assert requests[0]["revision"] == bge_m3.REVISION
    assert requests[0]["allow_patterns"] == list(bge_m3.FILES)
    # Особистий токен Hugging Face із комп'ютера не надсилаємо: модель відкрита.
    assert requests[0]["token"] is False


def test_second_start_does_not_go_online(tmp_path: Path, requests: list[dict[str, Any]]) -> None:
    download_model.download(tmp_path)
    download_model.download(tmp_path)

    assert len(requests) == 1


def test_download_command_works_without_database_settings(tmp_path: Path) -> None:
    """Контейнер із завантаженням не отримує жодного секрету, тож і вимагати їх не можна."""
    for file in bge_m3.FILES:
        path = bge_m3.model_folder(tmp_path) / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()

    # Порожнє значення перекриває .env, тому Settings() тут не створилися б.
    result = subprocess.run(  # noqa: S603  # запускаємо власний код
        [sys.executable, "-m", "app.integrations.download_model", str(tmp_path)],
        cwd=BACKEND_DIR,
        env={"POSTGRES_PORT": ""},
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    assert "model_already_downloaded" in result.stdout + result.stderr
