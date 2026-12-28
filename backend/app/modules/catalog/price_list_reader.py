"""Читає прайси в окремих процесах.

Потік не допоміг би: Python виконує лише один потік процесу за раз, тож важкий файл
сповільнював би відповіді всім. Від збою в такому процесі API теж не падає.
"""

import asyncio
from concurrent.futures import Executor, ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from functools import cache
from multiprocessing import get_context
from uuid import UUID

from app.core.config import get_settings
from app.core.errors import AppError, ConflictError, OverloadedError
from app.modules.catalog.price_list import PriceList, PriceListError, read_price_list

PROCESSES = get_settings().price_list_processes
# Разом із тими, що чекають. Наступним відмовляємо одразу, щоб черга не росла без кінця.
MAX_FILES = get_settings().max_price_lists
# Чиї файли зараз читаємо. Один бізнес не займе всі процеси.
_reading: set[UUID] = set()


@cache
def _get_processes() -> Executor:
    # Процеси з'являються з першим прайсом. spawn, бо копія процесу з потоками може зависнути.
    return ProcessPoolExecutor(PROCESSES, mp_context=get_context("spawn"))


async def read_in_process(tenant_id: UUID, content: bytes, *, max_rows: int) -> PriceList:
    if tenant_id in _reading:
        raise import_in_progress()
    if len(_reading) >= MAX_FILES:
        raise _overloaded()
    try:
        future = _get_processes().submit(read_price_list, content, max_rows=max_rows)
        _reading.add(tenant_id)
        # Клієнт міг розірвати з'єднання, а файл ще читається. Тому місце звільняємо тут.
        future.add_done_callback(lambda _: _reading.discard(tenant_id))
        return await asyncio.wrap_future(future)
    except PriceListError as error:
        raise AppError("bad_price_list", str(error)) from error
    except BrokenProcessPool as error:
        # Процес зупинила система, наприклад забракло пам'яті. Наступний прайс створить нові.
        _get_processes.cache_clear()
        raise _overloaded() from error


def import_in_progress() -> ConflictError:
    return ConflictError("import_in_progress", "Каталог саме оновлюється. Спробуйте за хвилину")


def _overloaded() -> OverloadedError:
    return OverloadedError("overloaded", "Зараз забагато запитів. Спробуйте за хвилину")
