import logging
from datetime import datetime

from domain.entities import MarketText
from domain.use_cases.ports import RepositoryPort

logger = logging.getLogger(__name__)


def record_texts(repo: RepositoryPort, texts: list[MarketText], seen_at: datetime) -> None:
    """Keep the wording history. A failure (e.g. the table is missing on an old database) is only logged:
    it must not stop the collection of prices, trades and resolutions."""
    try:
        repo.save_market_texts(texts, seen_at)
    except Exception as e:
        logger.error("Failed to save %d market texts: %s", len(texts), e)
