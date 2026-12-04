#!/usr/bin/env python3
"""Summarize memory.log written by the game (src/psp/memlog.c).

    python3 tools/memlog_report.py /path/to/PSP/GAME/RECVX/memory.log
    python3 tools/memlog_report.py memory.log --all        # every session
    python3 tools/memlog_report.py memory.log --csv rooms.csv

Shows peaks for the session, a per-room table and an estimate of whether the
same run would fit in a PSP-1000's user memory. Memory figures are KiB in the
log and MiB in the report.
"""
import argparse
import csv
from dataclasses import dataclass, field
from pathlib import Path
import sys

# User memory a PSP-1000 gives a game (the 32 MiB model's user partition).
PSP1000_USER_KIB = 24 * 1024
NUMERIC = ('frame', 'heap_used', 'heap_size', 'heap_peak', 'kfree', 'klargest', 'arena_used',
           'arena_free', 'source', 'rdx', 'load_ms', 'arena_peak', 'text', 'data', 'bss',
           'heap_setting_kb', 'threshold_kb', 'kfree_min', 'klargest_min', 'result')


@dataclass
class Line:
    time: float
    event: str
    fields: dict


@dataclass
class Room:
    name: str
    visits: int = 0
    load_ms: list = field(default_factory=list)
    source: int = 0
    rdx: int = 0
    heap_used_loaded: int = 0
    heap_size: int = 0
    kfree_min: int = 0
    arena_used: int = 0


def parse_line(text):
    parts = text.split()
    if len(parts) < 2:
        return None
    try:
        time = float(parts[0])
    except ValueError:
        return None
    fields = {}
    for part in parts[2:]:
        key, sep, value = part.partition('=')
        if not sep:
            continue
        if key in NUMERIC:
            try:
                value = int(value)
            except ValueError:
                continue
        fields[key] = value
    return Line(time, parts[1], fields)


def sessions(lines):
    """Split into runs; each starts with a boot line."""
    current = []
    for line in lines:
        if line.event == 'boot' and current:
            yield current
            current = []
        current.append(line)
    if current:
        yield current


def lowest(values):
    values = [v for v in values if v]
    return min(values) if values else 0


def summarize(session):
    boot = next((line for line in session if line.event == 'boot'), None)
    rooms = {}
    for line in session:
        room_name = line.fields.get('room', '-')
        if line.event == 'room_begin':
            rooms.setdefault(room_name, Room(room_name)).visits += 1
        room = rooms.get(room_name)
        if not room:
            continue
        room.kfree_min = lowest([room.kfree_min, line.fields.get('kfree', 0)])
        room.heap_size = max(room.heap_size, line.fields.get('heap_size', 0))
        room.arena_used = max(room.arena_used, line.fields.get('arena_used', 0))
        if line.event == 'room_begin':
            room.source = max(room.source, line.fields.get('source', 0))
        elif line.event == 'room_set':
            room.rdx = max(room.rdx, line.fields.get('rdx', 0))
        elif line.event == 'room_end':
            room.load_ms.append(line.fields.get('load_ms', 0))
            room.heap_used_loaded = max(room.heap_used_loaded, line.fields.get('heap_used', 0))
    def peak(key):
        return max((line.fields.get(key, 0) for line in session), default=0)
    summary = {
        'build': boot.fields.get('build', '?') if boot else '?',
        'duration_s': session[-1].time - session[0].time,
        'program': sum(boot.fields.get(k, 0) for k in ('text', 'data', 'bss')) if boot else 0,
        'heap_peak': peak('heap_peak'),
        'heap_used_max': peak('heap_used'),
        'arena_peak': max(peak('arena_used'), peak('arena_peak')),
        'kfree_start': next((line.fields['kfree'] for line in session if line.fields.get('kfree')), 0),
        'kfree_min': lowest([line.fields.get('kfree', 0) for line in session] +
                            [line.fields.get('kfree_min', 0) for line in session]),
        'klargest_min': lowest([line.fields.get('klargest', 0) for line in session] +
                               [line.fields.get('klargest_min', 0) for line in session]),
        'rooms': list(rooms.values()),
        'movies': [line.fields.get('movie', '?') for line in session if line.event == 'movie_begin'],
        'stops': [line.fields.get('service', '?') for line in session if line.event == 'stop'],
        'low_memory': any(line.event == 'low_memory' for line in session),
        'exited': any(line.event == 'exit' for line in session),
        'lines': len(session),
    }
    # Memory the run needed from the user partition: the program image, the
    # heap at its largest, and what was taken from the reserve outside the heap.
    reserve_used = max(0, summary['kfree_start'] - summary['kfree_min'])
    summary['needed'] = summary['program'] + summary['heap_peak'] + reserve_used
    return summary


def mib(kib):
    return f'{kib / 1024:.1f}'


def report(summary, budget, out):
    p = lambda *a: print(*a, file=out)
    p(f"Session: build {summary['build']}, {summary['duration_s'] / 60:.1f} min, {summary['lines']} log lines"
      + ('' if summary['exited'] else ' (no exit line: crashed, power-off or still running)'))
    p(f"  Program image      {mib(summary['program']):>6} MiB")
    p(f"  Heap peak          {mib(summary['heap_peak']):>6} MiB  (most the heap ever took)")
    p(f"  Heap in use, max   {mib(summary['heap_used_max']):>6} MiB")
    p(f"  Engine arena peak  {mib(summary['arena_peak']):>6} MiB  (of the fixed 12 MiB)")
    p(f"  Reserve free, min  {mib(summary['kfree_min']):>6} MiB  largest block min {mib(summary['klargest_min'])} MiB")
    if summary['low_memory']:
        p('  WARNING: the reserve outside the heap ran low (largest block under 512 KiB)')
    for stop in summary['stops']:
        p(f'  STOP: {stop}')
    if summary['rooms']:
        p('')
        p(f"  {'Room':8} {'Visits':>6} {'Load ms':>8} {'File':>6} {'RDX':>6} {'Heap used':>10} {'Heap size':>10} {'Arena':>6} {'Reserve':>8}")
        p(f"  {'':8} {'':>6} {'(max)':>8} {'MiB':>6} {'MiB':>6} {'loaded':>10} {'max':>10} {'MiB':>6} {'min MiB':>8}")
        for room in sorted(summary['rooms'], key=lambda r: -r.heap_size):
            p(f"  {room.name:8} {room.visits:>6} {max(room.load_ms, default=0):>8} {mib(room.source):>6} "
              f"{mib(room.rdx):>6} {mib(room.heap_used_loaded):>10} {mib(room.heap_size):>10} "
              f"{mib(room.arena_used):>6} {mib(room.kfree_min):>8}")
        p('  (Heap used loaded: in use right after the room finished loading. Heap size max: the heap')
        p('   while in that room, including the load and any overlap with the previous room.)')
    if summary['movies']:
        p(f"\n  Movies played: {len(summary['movies'])} ({', '.join(summary['movies'][:8])}"
          f"{', ...' if len(summary['movies']) > 8 else ''})")
    p('')
    if summary['program'] and summary['heap_peak']:
        margin = budget - summary['needed']
        verdict = (f'fits with {mib(margin)} MiB to spare' if margin >= 0
                   else f'does NOT fit: about {mib(-margin)} MiB short')
        p(f"  PSP-1000 estimate: this run needed about {mib(summary['needed'])} MiB of user memory; "
          f"a PSP-1000 has about {mib(budget)} MiB -> {verdict}.")
        p('  (Estimate: program + heap peak + reserve used. Firmware modules loaded before the game')
        p('   and thread stacks make the real figure somewhat higher.)')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('log', type=Path, help='memory.log from beside EBOOT.PBP')
    parser.add_argument('--all', action='store_true', help='report every session, not just the last')
    parser.add_argument('--budget-kib', type=int, default=PSP1000_USER_KIB,
                        help=f'user memory to compare against (default {PSP1000_USER_KIB} KiB, PSP-1000)')
    parser.add_argument('--csv', type=Path, help='also write the per-room table of the reported sessions as CSV')
    args = parser.parse_args(argv)
    try:
        text = args.log.read_text(encoding='utf-8', errors='replace')
    except OSError as error:
        parser.error(str(error))
    lines = [line for line in map(parse_line, text.splitlines()) if line]
    runs = list(sessions(lines))
    if not runs:
        print('No log lines found.', file=sys.stderr)
        return 1
    chosen = runs if args.all else runs[-1:]
    summaries = [summarize(run) for run in chosen]
    for index, summary in enumerate(summaries):
        if index:
            print()
        report(summary, args.budget_kib, sys.stdout)
    if args.csv:
        with args.csv.open('w', newline='') as stream:
            writer = csv.writer(stream)
            writer.writerow(['session_build', 'room', 'visits', 'load_ms_max', 'file_kib', 'rdx_kib',
                             'heap_used_kib', 'heap_size_max_kib', 'arena_used_kib', 'kfree_min_kib'])
            for summary in summaries:
                for room in summary['rooms']:
                    writer.writerow([summary['build'], room.name, room.visits, max(room.load_ms, default=0),
                                     room.source, room.rdx, room.heap_used_loaded, room.heap_size,
                                     room.arena_used, room.kfree_min])
    return 0


if __name__ == '__main__':
    sys.exit(main())
