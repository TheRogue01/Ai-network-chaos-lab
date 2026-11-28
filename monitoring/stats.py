"""Small statistics helpers used by the monitoring code."""

import math


def summarize(values):
    """avg/min/max/jitter/p95 of a list (None values are ignored).

    jitter = mean absolute difference between consecutive values, in arrival order.
    """
    values = [v for v in values if v is not None]
    if not values:
        return {"count": 0, "avg": None, "min": None, "max": None, "jitter": None, "p95": None}
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, math.ceil(0.95 * len(ordered)) - 1))
    jitter = None
    if len(values) > 1:
        diffs = [abs(values[i] - values[i - 1]) for i in range(1, len(values))]
        jitter = sum(diffs) / len(diffs)
    return {
        "count": len(values),
        "avg": sum(values) / len(values),
        "min": ordered[0],
        "max": ordered[-1],
        "jitter": jitter,
        "p95": ordered[index],
    }


def counter_delta(current, previous):
    """Increase of a cumulative counter between two samples.

    Returns None if there is no previous value. If the counter went down
    (the component was restarted and reset it), the new value is the delta.
    """
    if previous is None:
        return None
    if current < previous:
        return current
    return current - previous
