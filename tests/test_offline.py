from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'qgis'))
from oneqgis.offline import grouped, read, save, path


class HistoryTest(unittest.TestCase):
    def test_adaptive(self):
        base = datetime(2026, 1, 1, 8, 0, tzinfo=timezone.utc)
        def event(minute):
            at = (base + timedelta(minutes=minute)).isoformat(timespec='microseconds')
            return dict(at=at,topic='layer:a',kind='UPDATE',actor='office',ref=str(minute))
        # Two layers in one commit and a full day that spans multiple API pages.
        events = [event(i) for i in reversed(range(480))]
        events.append(dict(event(0),topic='layer:b'))
        events.append(event(-481))
        expanded = set()
        def rows():
            return list(grouped(events,[dict(id='a',table='Lots'),dict(id='b',table='Roads')],expanded))
        self.assertEqual(len(rows()),2)
        expanded.add(rows()[0]['key'])
        self.assertEqual(len(rows()),10)
        self.assertIn('15:00 · 1 h',rows()[1]['label'])
        expanded.add(rows()[8]['key'])
        self.assertIn('08:45 · 15 min',rows()[9]['label'])
        expanded.add(rows()[12]['key'])
        self.assertIn('Lots',rows()[13]['label'])
        self.assertEqual(rows()[14]['ref'],'14')
        self.assertEqual(rows()[-4]['ref'],'0')
        self.assertIn('Roads',rows()[-3]['label'])
        self.assertEqual(rows()[-2]['ref'],'0')
        self.assertEqual(rows()[0]['key'],'2026-01-01')
        self.assertEqual(rows()[-1]['key'],'2025-12-31')
        across_midnight = [event(-480),event(-481)]
        self.assertEqual(len(list(grouped(across_midnight,[],set()))),2)
        self.assertEqual(len(list(grouped([event(900),event(-479)],[],set()))),1)

    def test_immutable_window_and_isolation(self):
        with TemporaryDirectory() as d:
            f = path(Path(d)/'cache','project','a')
            self.assertNotEqual(f,path(Path(d)/'cache','project','b'))
            start='2026-01-01T01:00:00.000000+00:00'
            end='2026-01-01T02:00:00.000000+00:00'
            event=dict(at=end,actor='user',uid='9007199254740993',rev='4',kind='delete',value=None)
            data=dict(start=start,end=end,project='project',bbox=[],layers=[dict(id='layer',events=[event])],
                      designs=[dict(at=start,actor='owner',xml='<qgis/>')])
            save(f,'project',data)
            initial=read(f)
            self.assertEqual(initial[2][0]['ref'],event['uid'])
            data['layers'][0]['events'].append(event)
            with self.assertRaises(sqlite3.IntegrityError):
                save(f,'project',data)
            self.assertEqual(initial,read(f))
