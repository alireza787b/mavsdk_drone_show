import logging
import math


def safe_int(value, default=0):
    try:
        if value is None:
            return default
        return int(value)
    except (ValueError, TypeError) as e:
        logging.debug(f"Error converting value to int: {e}. Using default {default}.")
        return default

def safe_float(value, default=0.0):
    """Convert a configured number, falling back to an explicit default.

    Use this for settings where a missing value has a known substitute.
    Do not use it for a live measurement: a missing yaw or altitude must stay
    unknown instead of looking like a real zero.
    """
    try:
        if value is None:
            logging.warning(f"Expected float, got None. Using default {default}.")
            return default
        parsed = float(value)
        if not math.isfinite(parsed):
            logging.error(
                f"Non-finite float value {value!r}. Using default {default}."
            )
            return default
        return parsed
    except (ValueError, TypeError) as e:
        logging.error(f"Error converting value to float: {e}. Using default {default}.")
        return default


def optional_float(value):
    """Return a finite measurement, or None when the sample is missing or unusable.

    A genuine zero stays zero. NaN, infinity, and a non-numeric sample stay unknown.
    """
    if value is None:
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(parsed):
        return None
    return parsed

# Safely get nested values and handle if dict or key does not exist
def safe_get(dct, key, default=None):
    try:
        if dct is None or key not in dct:
            logging.warning(f"Key '{key}' missing in dict or dict is None. Using default {default}.")
            return default
        return dct[key]
    except (AttributeError, TypeError) as e:
        logging.error(f"Error accessing key '{key}' in dict: {e}. Using default {default}.")
        return default