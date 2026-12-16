"""Deterministische late-run-state (dag 9, 8 slots) voor timing- en top-N-tests (HOME-241)."""

from __future__ import annotations

from backend.log_watcher import OwnedItem
from backend.main import AppContext


def make_late_ctx(day: int = 9, n_board: int = 7, n_stash: int = 4) -> AppContext:
    ctx = AppContext()
    gd = ctx.gamedata
    st = ctx.state
    st.reset_run(source="manual", keep_hero=False)
    st.hero = "Dooley"
    st.day = day
    st.level = 9
    st.gold = 25
    st.health = st.health_max = 400
    st.set_manual_max_slots(10)
    pool = sorted(
        (c for c in gd.playable_items if c.is_combat_item and c.slots == 1 and c.heroes and "Dooley" in c.heroes),
        key=lambda c: c.id,
    )
    if len(pool) < n_board + n_stash + 3:
        pool = sorted((c for c in gd.playable_items if c.is_combat_item and c.slots == 1), key=lambda c: c.id)
    step = max(1, len(pool) // (n_board + n_stash + 3))
    picks = [pool[i * step] for i in range(n_board + n_stash + 3)]

    def owned(i: int, c, socket: int, section: str) -> OwnedItem:
        return OwnedItem(f"i{i}", c.id, c.title, c.size, c.slots, "Silver", socket, section)

    st.board = [owned(i, c, i, "Player") for i, c in enumerate(picks[:n_board])]
    st.stash = [owned(100 + i, c, i, "Storage") for i, c in enumerate(picks[n_board : n_board + n_stash])]
    for c in picks[n_board + n_stash :]:
        st.add_offer(c.id, source="manual", confidence=100.0)
    for sk in list(gd.skills_by_id.values())[:3]:
        st.add_offered_skill(sk.id, source="manual", confidence=100.0)
    enc = gd.search_encounters("", limit=2)
    for e in enc:
        st.add_offered_encounter(e["id"], source="manual", confidence=100.0)
    return ctx
