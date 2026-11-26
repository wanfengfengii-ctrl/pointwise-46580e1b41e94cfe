import sqlite3

from release.repository import IssuedProgram
from show.repository import ShowSession
from catchup.planning import DirectedAction, choose_directed_action
from catchup.store import end_directed, list_directed, list_seats, start_directed


def run_directed_tick(
    connection: sqlite3.Connection, issued: IssuedProgram, show: ShowSession, tick: int
) -> DirectedAction | None:
    """Advance the shared directed source over the tick [tick, tick+1).

    ``show`` already carries next_tick == tick+1 from the official playback
    step, so the decision is made against the pre-tick position. Returns None
    when the show never admitted a catch-up seat, preserving the original
    response shape for shows without catch-up.
    """
    seats = list_seats(connection, show.show_id)
    if not seats:
        return None

    directed = list_directed(connection, show.show_id)
    decision_show = _at_tick(show, tick)
    action = choose_directed_action(seats, directed, issued, decision_show)
    if action.kind == 'start':
        start_directed(connection, show.show_id, action.seat_id, action.segment_id, tick)
    if action.kind in ('start', 'continue'):
        length = issued.revision.segment(action.segment_id).length
        finish_tick = tick + 1
        if action.kind == 'start':
            start = tick
        else:
            active = next(
                interval for interval in directed
                if interval.seat_id == action.seat_id and interval.segment_id == action.segment_id
                and interval.end_tick is None
            )
            start = active.start_tick
        if start + length == finish_tick:
            end_directed(connection, show.show_id, action.seat_id, action.segment_id, finish_tick)
    return action


def _at_tick(show: ShowSession, tick: int) -> ShowSession:
    from dataclasses import replace
    return replace(show, next_tick=tick)
