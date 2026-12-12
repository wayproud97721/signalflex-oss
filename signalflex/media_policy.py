"""Opt-in Direct content selection, independent of AI and existing routing defaults."""

from typing import Literal

MediaKind = Literal['text', 'photo', 'gif', 'sticker', 'video', 'document', 'audio', 'poll', 'other']


def policy_sql(route_expression: str) -> str:
    """Load the policy in the existing message read, including when sending an edit."""
    if route_expression not in ('$2::bigint', 'd.routing_id'):
        raise ValueError('Invalid route expression')
    return f"""(SELECT p.allowed FROM direct_media_policies p
        WHERE p.source_id=m.source_id AND p.route_id IS NOT DISTINCT FROM {route_expression}) AS media_allowed"""


async def allowed_media(pool, source_id: int, route_id: int | None) -> frozenset[str] | None:
    """An empty set blocks all formats. None means use the route's original behavior."""
    allowed = await pool.fetchval("""SELECT allowed FROM direct_media_policies
        WHERE source_id=$1 AND route_id IS NOT DISTINCT FROM $2::bigint""", source_id, route_id)
    return frozenset(allowed) if allowed is not None else None
