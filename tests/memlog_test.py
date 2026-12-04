"""Tests for the memory logger (src/psp/memlog.c) and tools/memlog_report.py.

Builds memlog.c for the host with a small driver, runs a fake session and
checks the log with the report tool. Needs a C compiler (cc or $HOST_CC).
"""
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import memlog_report  # noqa: E402

CC = os.environ.get('HOST_CC') or shutil.which('cc') or shutil.which('gcc')


@unittest.skipUnless(CC, 'no host C compiler')
class MemlogHostTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.temp.name)
        cls.driver = cls.dir / 'memlog-driver'
        subprocess.run([CC, '-std=c11', '-O1', '-Wall', '-Wextra', '-Werror', '-I', str(ROOT / 'include'),
                        str(ROOT / 'src/psp/memlog.c'), str(ROOT / 'tests/memlog_host_driver.c'),
                        '-o', str(cls.driver)], check=True)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def run_session(self, folder):
        data = folder / 'data'
        data.mkdir(parents=True, exist_ok=True)
        subprocess.run([str(self.driver), str(data)], check=True)
        return folder / 'memory.log'

    def test_session_log(self):
        log = self.run_session(self.dir / 'one')
        lines = [memlog_report.parse_line(text) for text in log.read_text().splitlines()]
        self.assertTrue(all(lines), 'every line parses')
        events = [line.event for line in lines]
        self.assertEqual(events[0], 'boot')
        self.assertEqual(events.count('room_begin'), 3)
        self.assertEqual(events.count('room_end'), 3)
        self.assertEqual(events.count('sample'), 2)
        for line in lines:  # every line carries the full snapshot
            for key in ('frame', 'room', 'heap_used', 'heap_size', 'heap_peak', 'kfree', 'klargest',
                        'arena_used', 'arena_free'):
                self.assertIn(key, line.fields, (line.event, key))
        movie = next(line for line in lines if line.event == 'movie_begin')
        self.assertEqual(movie.fields['movie'], 'MV_000_intro.pmf')
        stop = next(line for line in lines if line.event == 'stop')
        self.assertEqual(stop.fields['service'], 'invalid_room___test_fault')
        rooms = [line.fields['room'] for line in lines if line.event == 'room_begin']
        self.assertEqual(rooms, ['RM_1010', 'RM_1023', 'RM_1010'])
        end = next(line for line in lines if line.event == 'room_end' and line.fields['room'] == 'RM_1023')
        self.assertGreaterEqual(end.fields['heap_used'], 3 * 1024)
        self.assertEqual(end.fields['arena_used'], 5 * 1024)

        summary = memlog_report.summarize(lines)
        by_name = {room.name: room for room in summary['rooms']}
        self.assertEqual(by_name['RM_1010'].visits, 2)
        self.assertEqual(by_name['RM_1023'].rdx, 6144)
        self.assertEqual(summary['arena_peak'], 5 * 1024)
        self.assertEqual(summary['stops'], ['invalid_room___test_fault'])
        self.assertTrue(summary['exited'])

    def test_sessions_append_and_rotate(self):
        folder = self.dir / 'two'
        log = self.run_session(folder)
        self.run_session(folder)
        runs = list(memlog_report.sessions(
            [memlog_report.parse_line(t) for t in log.read_text().splitlines()]))
        self.assertEqual(len(runs), 2)
        with log.open('ab') as stream:  # push past the 1 MiB rotation size
            stream.write(b'0.000 filler\n' * 90000)
        self.run_session(folder)
        self.assertTrue((folder / 'memory.old.log').is_file())
        self.assertEqual(log.read_text().splitlines()[0].split()[1], 'boot')


PSP_LOG = """\
0.000 boot frame=0 room=- heap_used=300 heap_size=400 heap_peak=400 kfree=4000 klargest=3900 arena_used=0 arena_free=0 build=Dec__4_2026_23:40:00 text=2045 data=179 bss=4126 heap_setting_kb=-1 threshold_kb=4096
1.200 ready frame=0 room=- heap_used=12600 heap_size=12700 heap_peak=12700 kfree=3600 klargest=3500 arena_used=0 arena_free=12288
40.000 room_begin frame=1100 room=RM_1000 heap_used=12700 heap_size=12800 heap_peak=13000 kfree=3500 klargest=3400 arena_used=200 arena_free=12088 source=600
40.900 room_set frame=1100 room=RM_1000 heap_used=12800 heap_size=12900 heap_peak=13100 kfree=3500 klargest=3400 arena_used=6000 arena_free=6288 rdx=5200
42.000 room_end frame=1101 room=RM_1000 heap_used=19000 heap_size=19500 heap_peak=19800 kfree=3400 klargest=3300 arena_used=9000 arena_free=3288 load_ms=2000 arena_peak=9000
52.000 sample frame=1400 room=RM_1000 heap_used=19100 heap_size=19500 heap_peak=19800 kfree=3400 klargest=3300 arena_used=9000 arena_free=3288 kfree_min=3300 klargest_min=3200 arena_peak=9000
"""


class MemlogReportTest(unittest.TestCase):
    def test_estimate_and_report(self):
        lines = [memlog_report.parse_line(t) for t in PSP_LOG.splitlines()]
        summary = memlog_report.summarize(lines)
        self.assertEqual(summary['program'], 2045 + 179 + 4126)
        self.assertEqual(summary['heap_peak'], 19800)
        self.assertEqual(summary['kfree_min'], 3300)
        # program + heap peak + reserve used (4000 - 3300)
        self.assertEqual(summary['needed'], 6350 + 19800 + 700)
        out = io.StringIO()
        memlog_report.report(summary, memlog_report.PSP1000_USER_KIB, out)
        text = out.getvalue()
        self.assertIn('RM_1000', text)
        self.assertIn('does NOT fit', text)
        self.assertIn('no exit line', text)
        out = io.StringIO()
        memlog_report.report(summary, 64 * 1024, out)
        self.assertIn('fits with', out.getvalue())

    def test_cli(self):
        with tempfile.TemporaryDirectory() as temp:
            log = Path(temp) / 'memory.log'
            log.write_text(PSP_LOG + 'garbage line\n\n')
            result = subprocess.run([sys.executable, str(ROOT / 'tools/memlog_report.py'), str(log),
                                     '--csv', str(Path(temp) / 'rooms.csv')],
                                    stdout=subprocess.PIPE, text=True, check=True)
            self.assertIn('PSP-1000 estimate', result.stdout)
            self.assertIn('RM_1000', (Path(temp) / 'rooms.csv').read_text())


if __name__ == '__main__':
    unittest.main(verbosity=2)
