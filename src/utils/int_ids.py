"""Integer id lists from request bodies."""


def coerce_int_ids(raw, *, strict: bool = False) -> list[int] | None:
    """De-duplicated ints from a list; lenient mode coerces and drops bad entries, strict returns None on any non-int."""
    if not isinstance(raw, list):
        return None if strict else []
    out = []
    for value in raw:
        if strict:
            if isinstance(value, bool) or not isinstance(value, int):
                return None
            out.append(value)
            continue
        try:
            out.append(int(value))
        except (TypeError, ValueError):
            continue
    return list(dict.fromkeys(out))
