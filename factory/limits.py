"""Small, versioned budget carried independently of optional review prose."""

CAPS = dict(decisions=15, consults=2, grills=1, stalled=2)


def initial() -> dict:
    return dict(version=1, **dict.fromkeys(CAPS, 0), spent=False, hold=False, corrected=False)


def validate(value) -> dict:
    if (type(value) is not dict or value.keys() != initial().keys()
            or type(value["version"]) is not int or value["version"] != 1
            or any(type(value[k]) is not int or not 0 <= value[k] <= cap for k, cap in CAPS.items())
            or any(type(value[k]) is not bool for k in ("spent", "hold", "corrected"))):
        raise ValueError("invalid orchestration limits")
    return value.copy()
