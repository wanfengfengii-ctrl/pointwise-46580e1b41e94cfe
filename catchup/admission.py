import sqlite3

from program.editions import require_identifier, require_integer
from release.repository import IssuedProgram
from show.repository import ShowSession
from catchup.planning import feasible, merge_windows
from catchup.store import CatchUpSeat, CatchUpConflict, list_seats, save_seat


MAX_SEATS = 2
MAX_SEGMENTS = 3


def _parse_windows(value, film_length: int) -> tuple[tuple[int, int], ...]:
    if not isinstance(value, list) or not value:
        raise ValueError('windows must be a nonempty array')
    windows = []
    for raw in value:
        if not isinstance(raw, list) or len(raw) != 2:
            raise ValueError('window must have two endpoints')
        start = require_integer(raw[0], 'window start')
        end = require_integer(raw[1], 'window end', 1)
        if not 0 <= start < end <= film_length:
            raise ValueError('window must satisfy 0 <= start < end <= edition length')
        windows.append((start, end))
    return merge_windows(windows)


def parse_request(body, film_length: int) -> tuple[str, tuple[str, ...], tuple[tuple[int, int], ...], int]:
    seat_id = require_identifier(body.get('seat_id'), 'seat_id')
    raw_segments = body.get('segment_ids')
    if not isinstance(raw_segments, list) or not 1 <= len(raw_segments) <= MAX_SEGMENTS:
        raise ValueError(f'segment_ids must contain 1 to {MAX_SEGMENTS} entries')
    segment_ids = tuple(require_identifier(value, 'segment_id') for value in raw_segments)
    if len(set(segment_ids)) != len(segment_ids):
        raise ValueError('segment_ids must be distinct')
    windows = _parse_windows(body.get('windows'), film_length)
    deadline = require_integer(body.get('deadline_tick'), 'deadline_tick')
    if not 0 <= deadline <= film_length:
        raise ValueError('deadline_tick must be between 0 and the edition length')
    return seat_id, segment_ids, windows, deadline


def admit_catch_up(
    connection: sqlite3.Connection,
    issued: IssuedProgram,
    show: ShowSession,
    body,
) -> CatchUpSeat:
    if show.closed:
        raise CatchUpConflict('show_already_closed')
    if show.edition_id is None:
        raise CatchUpConflict('edition_not_confirmed')

    edition = issued.revision.edition(show.edition_id)
    seat_id, segment_ids, windows, deadline = parse_request(body, edition.length)
    known_segments = {segment.segment_id for segment in issued.revision.segments}
    for segment_id in segment_ids:
        if segment_id not in known_segments:
            raise CatchUpConflict('segment_not_in_programme')

    existing = list_seats(connection, show.show_id)
    if any(seat.seat_id == seat_id for seat in existing):
        raise CatchUpConflict('seat_already_admitted')
    if len(existing) >= MAX_SEATS:
        raise CatchUpConflict('catch_up_capacity_full')

    completed = set(show.completed)
    for segment_id in segment_ids:
        if segment_id not in completed:
            raise CatchUpConflict('segment_not_formally_completed')

    seat = CatchUpSeat(seat_id, segment_ids, windows, deadline)
    if not feasible((*existing, seat), (), issued, show):
        raise CatchUpConflict('no_feasible_continuation')
    save_seat(connection, show.show_id, seat)
    return seat
