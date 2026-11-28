import logging
import math
from collections.abc import Callable


logger = logging.getLogger(__name__)


def run_catalog_scheduler(
    interval_hours: float,
    *,
    run_once: Callable[[], bool],
    wait: Callable[[float], None],
) -> None:
    if not math.isfinite(interval_hours) or interval_hours <= 0:
        raise ValueError("Catalog refresh interval must be positive and finite")

    interval_seconds = interval_hours * 60 * 60
    while True:
        if run_once():
            logger.info("Catalog refresh completed")
        else:
            logger.error("Catalog refresh failed; the last good catalog is retained")
        wait(interval_seconds)
