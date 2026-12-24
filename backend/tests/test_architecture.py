"""Межі між частинами коду. Опис правил: docs/specs, розділ «Правила меж»."""

import grimp
import pytest

# Верхній шар може брати код лише з нижчих. Файли з іншими назвами правило не обмежує.
LAYERS = ["router", "access", "tasks", "service", "repository", "models", "domain"]


def layer(file: str) -> str:
    """Великий модуль має кілька router: наприклад, router і team_router."""
    return "router" if file.endswith("_router") else file


def violation(importer: str, imported: str) -> str | None:
    """Пояснює, чим поганий цей імпорт. None, якщо все гаразд."""
    source, target = importer.split("."), imported.split(".")
    if source[1] == "core" and target[1] != "core":
        return "core не може залежати від решти застосунку"
    if source[1] == "integrations" and target[1] not in ("core", "integrations"):
        return "integrations залежить лише від core"
    if target[1] != "modules" or source[1] == "registry":
        return None

    if source[1:3] != target[1:3]:
        if target[2:4] == ["accounts", "access"] and layer(source[-1]) == "router":
            return None  # кожен router має знати, хто надсилає запит
        if target[3:4] != ["service"]:
            return "до чужого модуля звертаємось лише через його service"
        return None

    source_layer, target_layer = layer(source[-1]), layer(target[-1])
    if source_layer in LAYERS and target_layer in LAYERS:
        if LAYERS.index(source_layer) > LAYERS.index(target_layer):
            return f"{source_layer} не може імпортувати {target_layer}: це вищий шар"
    return None


@pytest.mark.parametrize(
    ("importer", "imported"),
    [
        ("app.core.queue", "app.modules.system.tasks"),
        ("app.integrations.telegram", "app.modules.channels.service"),
        ("app.modules.conversations.service", "app.modules.knowledge.repository"),
        ("app.agent.tools", "app.modules.catalog.models"),
        ("app.modules.knowledge.service", "app.modules.knowledge.tasks"),
        ("app.modules.knowledge.repository", "app.modules.knowledge.router"),
        ("app.modules.knowledge.service", "app.modules.accounts.access"),
        ("app.modules.accounts.service", "app.modules.accounts.access"),
        ("app.modules.accounts.service", "app.modules.accounts.team_router"),
        ("app.modules.accounts.router", "app.modules.knowledge.access"),
    ],
)
def test_rules_catch_bad_imports(importer: str, imported: str) -> None:
    assert violation(importer, imported) is not None


@pytest.mark.parametrize(
    ("importer", "imported"),
    [
        ("app.modules.knowledge.service", "app.core.queue"),
        ("app.modules.knowledge.tasks", "app.modules.knowledge.service"),
        ("app.modules.conversations.service", "app.modules.knowledge.service"),
        ("app.agent.tools", "app.modules.catalog.service"),
        ("app.modules.conversations.tasks", "app.agent.graph"),
        ("app.registry", "app.modules.knowledge.router"),
        ("app.modules.knowledge.router", "app.modules.accounts.access"),
        ("app.modules.system.dev_router", "app.modules.accounts.access"),
        ("app.modules.accounts.access", "app.modules.accounts.service"),
    ],
)
def test_rules_allow_good_imports(importer: str, imported: str) -> None:
    assert violation(importer, imported) is None


def test_our_code_follows_the_rules() -> None:
    graph = grimp.build_graph("app", cache_dir=None)
    problems = [
        f"{importer} -> {imported}: {problem}"
        for importer in sorted(graph.modules)
        for imported in sorted(graph.find_modules_directly_imported_by(importer))
        if "." in importer and "." in imported and (problem := violation(importer, imported))
    ]
    assert problems == []
