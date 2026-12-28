"""Provider response metadata helpers."""
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import math


def usage_int(value):
    return value if type(value) is int and 0 <= value <= 2**31-1 else None


def retry_after(value):
    try:
        return max(0, math.ceil(float(value)))
    except (ValueError, OverflowError, TypeError):
        try:
            return max(0, math.ceil((parsedate_to_datetime(value) -
                                    datetime.now(timezone.utc)).total_seconds()))
        except (ValueError, TypeError, OverflowError, AttributeError):
            return 0
