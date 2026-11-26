from dataclasses import dataclass
import json
import sqlite3


class CatchUpConflict(Exception):
    pass


@dataclass(frozen=True)
class CatchUpSeat:
    seat_id: str
    segment_ids: tuple[str, ...]
    windows: tuple[tuple[int, int], ...]
    deadline_tick: int


@dataclass(frozen=True)
class DirectedInterval:
    seat_id: str
    segment_id: str
    start_tick: int
    end_tick: int | None


def initialize_catchup_store(connection: sqlite3.Connection) -> None:
    connection.execute('''
        CREATE TABLE IF NOT EXISTS catch_up_seats (
            seat_row INTEGER PRIMARY KEY,
            show_id INTEGER NOT NULL REFERENCES show_sessions(show_id),
            seat_id TEXT NOT NULL,
            segment_ids TEXT NOT NULL,
            windows TEXT NOT NULL,
            deadline_tick INTEGER NOT NULL,
            UNIQUE (show_id, seat_id)
        )
    ''')
    connection.execute('''
        CREATE TABLE IF NOT EXISTS directed_intervals (
            directed_row INTEGER PRIMARY KEY,
            show_id INTEGER NOT NULL REFERENCES show_sessions(show_id),
            seat_id TEXT NOT NULL,
            segment_id TEXT NOT NULL,
            start_tick INTEGER NOT NULL CHECK (start_tick >= 0),
            end_tick INTEGER CHECK (end_tick > start_tick)
        )
    ''')


def save_seat(connection: sqlite3.Connection, show_id: int, seat: CatchUpSeat) -> None:
    connection.execute('''
        INSERT INTO catch_up_seats (show_id, seat_id, segment_ids, windows, deadline_tick)
        VALUES (?, ?, ?, ?, ?)
    ''', (
        show_id, seat.seat_id, json.dumps(seat.segment_ids, ensure_ascii=False),
        json.dumps(seat.windows, ensure_ascii=False), seat.deadline_tick,
    ))


def list_seats(connection: sqlite3.Connection, show_id: int) -> tuple[CatchUpSeat, ...]:
    rows = connection.execute('''
        SELECT seat_id, segment_ids, windows, deadline_tick FROM catch_up_seats
        WHERE show_id = ? ORDER BY seat_row
    ''', (show_id,)).fetchall()
    return tuple(
        CatchUpSeat(
            seat_id,
            tuple(json.loads(segment_ids)),
            tuple((start, end) for start, end in json.loads(windows)),
            deadline_tick,
        )
        for seat_id, segment_ids, windows, deadline_tick in rows
    )


def start_directed(
    connection: sqlite3.Connection, show_id: int, seat_id: str, segment_id: str, tick: int
) -> None:
    connection.execute('''
        INSERT INTO directed_intervals (show_id, seat_id, segment_id, start_tick)
        VALUES (?, ?, ?, ?)
    ''', (show_id, seat_id, segment_id, tick))


def end_directed(
    connection: sqlite3.Connection, show_id: int, seat_id: str, segment_id: str, tick: int
) -> None:
    cursor = connection.execute('''
        UPDATE directed_intervals SET end_tick = ?
        WHERE show_id = ? AND seat_id = ? AND segment_id = ?
              AND end_tick IS NULL AND start_tick < ?
    ''', (tick, show_id, seat_id, segment_id, tick))
    if cursor.rowcount != 1:
        raise RuntimeError('directed playback end requires an unfinished start')


def list_directed(connection: sqlite3.Connection, show_id: int) -> tuple[DirectedInterval, ...]:
    rows = connection.execute('''
        SELECT seat_id, segment_id, start_tick, end_tick FROM directed_intervals
        WHERE show_id = ? ORDER BY start_tick, directed_row
    ''', (show_id,)).fetchall()
    return tuple(DirectedInterval(*row) for row in rows)
