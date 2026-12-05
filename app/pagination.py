def paginate_query(items: list, *, total: int, limit: int, offset: int) -> dict:
    """Standard list envelope: callers pass the already-sliced page + full count."""
    return {"items": items, "total": total, "limit": limit, "offset": offset}
