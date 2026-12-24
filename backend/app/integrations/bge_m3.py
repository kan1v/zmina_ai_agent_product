"""Модель векторів BAAI/bge-m3: де лежать її файли і як вона рахує.

onnxruntime і tokenizers імпортуємо лише в load(): API цей файл теж бачить,
але модель йому не потрібна.
"""

import os
from collections.abc import Callable
from pathlib import Path

import structlog

REPO = "BAAI/bge-m3"
# Закріплена версія. Якщо її змінити, всі збережені вектори треба порахувати знову.
REVISION = "5617a9f61b028005a4858fdac845db406aefb181"
NAME = f"{REPO}@{REVISION[:8]}"
FILES = ("onnx/tokenizer.json", "onnx/model.onnx", "onnx/model.onnx_data")

# Токен — слово або його частина. Модель бере до 8192, але пам'ять росте як квадрат довжини.
MAX_TOKENS = 1024

# onnxruntime за замовчуванням надсилає Microsoft технічну статистику. Вимикаємо до імпорту.
os.environ["ORT_DISABLE_TELEMETRY"] = "1"

logger = structlog.get_logger()


class ModelNotDownloadedError(RuntimeError):
    def __init__(self, folder: Path) -> None:
        super().__init__(
            f"Немає файлів моделі в {folder}. Завантажте їх: docker compose up models "
            "або uv run python -m app.integrations.download_model"
        )


def model_folder(models_dir: Path) -> Path:
    return models_dir / NAME.replace("/", "--")


def is_downloaded(models_dir: Path) -> bool:
    return all((model_folder(models_dir) / file).is_file() for file in FILES)


def load(models_dir: Path, *, threads: int) -> Callable[[str], list[float]]:
    """Читає модель у пам'ять і повертає функцію, яка рахує вектор."""
    if not is_downloaded(models_dir):
        raise ModelNotDownloadedError(model_folder(models_dir))

    import numpy as np
    import onnxruntime
    from tokenizers import Tokenizer, Truncation

    tokenizer_file, model_file, _ = (model_folder(models_dir) / file for file in FILES)
    settings = Tokenizer.from_file(tokenizer_file)
    settings.truncation = Truncation(max_length=MAX_TOKENS)
    tokenizer = settings.compile()

    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = threads
    # Інакше пам'ять, узята для найдовшого тексту, лишалася б зайнятою назавжди.
    options.enable_cpu_mem_arena = False
    session = onnxruntime.InferenceSession(
        str(model_file), options, providers=["CPUExecutionProvider"]
    )
    logger.info("embedding_model_loaded", model=NAME)

    def compute(text: str) -> list[float]:
        tokens = tokenizer.encode(text).ids
        if len(tokens) >= MAX_TOKENS:
            logger.warning("embedding_text_cut", max_tokens=MAX_TOKENS)
        # Модель чекає на список текстів, а в нас він з одного. Маска з одиниць: усе це текст.
        input_ids = np.array([tokens], dtype=np.int64)
        [vectors] = session.run(
            ["sentence_embedding"],
            {"input_ids": input_ids, "attention_mask": np.ones_like(input_ids)},
        )
        vector: list[float] = vectors[0].tolist()
        return vector

    return compute
