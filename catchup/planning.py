from dataclasses import dataclass

from release.repository import IssuedProgram
from show.repository import ShowSession
from catchup.store import CatchUpSeat, DirectedInterval


@dataclass(frozen=True)
class DirectedAction:
    kind: str
    seat_id: str | None = None
    segment_id: str | None = None

    def public_view(self) -> dict:
        if self.kind == 'wait':
            return {'kind': 'wait', 'seat_id': None, 'segment_id': None}
        return {'kind': self.kind, 'seat_id': self.seat_id, 'segment_id': self.segment_id}


def merge_windows(windows) -> tuple[tuple[int, int], ...]:
    """Merge overlapping or touching half-open windows and keep them sorted."""
    merged = []
    for start, end in sorted(windows):
        if merged and start <= merged[-1][1]:
            if end > merged[-1][1]:
                merged[-1] = (merged[-1][0], end)
        else:
            merged.append((start, end))
    return tuple(merged)


def formal_intervals(issued: IssuedProgram, show: ShowSession) -> tuple[tuple[int, int], ...]:
    """Occupied beats of the official narration, including continuation beats."""
    edition_id = show.edition_id
    if edition_id is None:
        # Before a double-edition confirmation the shared prefix is fixed; but
        # catch-up admission is not allowed until the edition is settled.
        edition_id = issued.revision.editions[0].edition_id
    starts = next(starts for candidate, starts in issued.basis.edition_starts if candidate == edition_id)
    intervals = []
    for start, segment_id in starts:
        length = issued.revision.segment(segment_id).length
        intervals.append((start, start + length))
    return tuple(sorted(intervals))


def _segment_lengths(issued: IssuedProgram) -> dict[str, int]:
    return {segment.segment_id: segment.length for segment in issued.revision.segments}


def _seat_pending(
    seat: CatchUpSeat, directed: tuple[DirectedInterval, ...]
) -> tuple[str, ...]:
    done = {interval.segment_id for interval in directed if interval.seat_id == seat.seat_id}
    return tuple(segment_id for segment_id in seat.segment_ids if segment_id not in done)


def pending_by_seat(
    seats: tuple[CatchUpSeat, ...], directed: tuple[DirectedInterval, ...]
) -> dict[str, tuple[str, ...]]:
    return {seat.seat_id: _seat_pending(seat, directed) for seat in seats}


def in_flight(directed: tuple[DirectedInterval, ...]) -> DirectedInterval | None:
    unfinished = [interval for interval in directed if interval.end_tick is None]
    if not unfinished:
        return None
    if len(unfinished) > 1:
        raise RuntimeError('a single directed source cannot have two unfinished segments')
    return unfinished[0]


def _blocked_at(tick: int, blocked: tuple[tuple[int, int], ...]) -> int | None:
    """Return the end of the blocked half-open interval covering tick, if any."""
    for start, end in blocked:
        if start <= tick < end:
            return end
    return None


def _earliest_fit(
    tick: int, length: int, deadline: int, windows: tuple[tuple[int, int], ...],
    blocked: tuple[tuple[int, int], ...],
) -> int | None:
    """Earliest start >= tick where a continuous segment fits one audible window.

    A segment must play without interruption, so it may never straddle an
    officially occupied beat even when that beat lies inside an audible window.
    """
    for window_start, window_end in windows:
        start = max(tick, window_start)
        if start >= window_end:
            continue
        # The whole continuous segment must stay inside this audible window.
        if start + length > window_end:
            continue
        if start + length <= deadline:
            covering_end = _blocked_at(start, blocked)
            # Half-open intervals may end exactly when a blocked beat begins.
            if covering_end is None or start + length <= covering_end:
                return start
    return None


def _can_schedule(
    seat_order, pending, seats_by_id, lengths, blocked, from_tick, memo
) -> bool:
    key = (from_tick, tuple((seat_id, pending[seat_id]) for seat_id in seat_order))
    if key in memo:
        return memo[key]
    choices = []
    for seat_id in seat_order:
        remaining = pending[seat_id]
        if not remaining:
            continue
        seat = seats_by_id[seat_id]
        for segment_id in remaining:
            start = _earliest_fit(
                from_tick, lengths[segment_id], seat.deadline_tick, seat.windows, blocked
            )
            if start is not None:
                choices.append((start + lengths[segment_id], seat_id, segment_id, start))
    # Earliest-finishing work first never removes a feasible continuation.
    choices.sort(key=lambda choice: (choice[0], choice[1], choice[2]))
    for finish, seat_id, segment_id, start in choices:
        if any(start < end and finish > begin for begin, end in blocked):
            continue
        next_pending = {
            candidate: tuple(s for s in segments if not (candidate == seat_id and s == segment_id))
            for candidate, segments in pending.items()
        }
        if _can_schedule(seat_order, next_pending, seats_by_id, lengths, blocked, finish, memo):
            memo[key] = True
            return True
    feasible = all(not pending[seat_id] for seat_id in seat_order)
    memo[key] = feasible
    return feasible


def feasible(
    seats: tuple[CatchUpSeat, ...],
    directed: tuple[DirectedInterval, ...],
    issued: IssuedProgram,
    show: ShowSession,
) -> bool:
    """Whether every accepted seat can still finish all of its obligations."""
    lengths = _segment_lengths(issued)
    blocked = formal_intervals(issued, show)
    active = in_flight(directed)
    seat_order = tuple(seat.seat_id for seat in seats)
    seats_by_id = {seat.seat_id: seat for seat in seats}
    pending = pending_by_seat(seats, directed)

    if active is not None:
        seat = seats_by_id[active.seat_id]
        length = lengths[active.segment_id]
        finish = active.start_tick + length
        # The started segment must stay inside its audible window, finish by the
        # deadline, and never overlap an official occupied beat.
        if finish > seat.deadline_tick:
            return False
        if not any(start <= active.start_tick and finish <= end for start, end in seat.windows):
            return False
        if any(not (finish <= begin or active.start_tick >= end) for begin, end in blocked):
            return False
        blocked = tuple(sorted((*blocked, (active.start_tick, finish))))
        from_tick = max(show.next_tick, finish)
        pending[active.seat_id] = tuple(
            segment_id for segment_id in pending[active.seat_id] if segment_id != active.segment_id
        )
    else:
        from_tick = show.next_tick

    return _can_schedule(seat_order, pending, seats_by_id, lengths, blocked, from_tick, {})


def _directed_wait() -> DirectedAction:
    return DirectedAction('wait')


def choose_directed_action(
    seats: tuple[CatchUpSeat, ...],
    directed: tuple[DirectedInterval, ...],
    issued: IssuedProgram,
    show: ShowSession,
) -> DirectedAction:
    """Pick the directed action for the current tick without breaking any promise."""
    lengths = _segment_lengths(issued)
    blocked = formal_intervals(issued, show)
    active = in_flight(directed)
    tick = show.next_tick

    if active is not None:
        return DirectedAction('continue', active.seat_id, active.segment_id)

    pending = pending_by_seat(seats, directed)
    for seat in seats:
        for segment_id in pending[seat.seat_id]:
            start = _earliest_fit(
                tick, lengths[segment_id], seat.deadline_tick, seat.windows, blocked
            )
            if start != tick:
                continue
            simulated = directed + (DirectedInterval(seat.seat_id, segment_id, tick, None),)
            if feasible(seats, simulated, issued, show):
                return DirectedAction('start', seat.seat_id, segment_id)
    return _directed_wait()
