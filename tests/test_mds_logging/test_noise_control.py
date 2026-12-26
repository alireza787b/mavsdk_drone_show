"""Tests for external logger noise suppression."""

from __future__ import annotations

import logging
import pytest

from mds_logging import configure_external_loggers


@pytest.mark.parametrize("name", ["urllib3.connectionpool", "httpcore", "docker.utils.config"])
def test_configure_external_loggers_suppresses_http_client_debug_noise(name):
    logger = logging.getLogger(name)
    original_level = logger.level
    try:
        logger.setLevel(logging.DEBUG)
        configure_external_loggers()
        assert logger.level == logging.WARNING
    finally:
        logger.setLevel(original_level)


def test_configure_external_loggers_does_not_lower_existing_stricter_level():
    logger = logging.getLogger("uvicorn.access")
    original_level = logger.level
    try:
        logger.setLevel(logging.ERROR)
        configure_external_loggers()
        assert logger.level == logging.ERROR
    finally:
        logger.setLevel(original_level)
