import unittest
from rolewatch.demo import DEMO_LABELS, DEMO_PROFILE, DEMO_SOURCES, FIXTURE_ASSESSMENTS, demo_postings

class DemoTests(unittest.TestCase):
    def test_fixture_coverage_and_evidence(self):
        jobs=demo_postings(DEMO_SOURCES[0]); self.assertEqual(len(jobs),9)
        self.assertEqual(len({j['key'] for j in jobs}),len(jobs))
        self.assertIn('BR',next(j for j in jobs if j['key']=='agent')['countries'])
        self.assertEqual(next(j for j in jobs if j['key']=='ambiguous')['location_scope'],'unknown')
        for key, assessments in FIXTURE_ASSESSMENTS.items():
            job=next(j for j in jobs if j['key']==key)
            for a in assessments:
                for ev in a['evidence']: self.assertIn(ev['quote'],job['description'])
        self.assertEqual(DEMO_PROFILE['country'],'Brazil')
        self.assertEqual(DEMO_LABELS['german'],'excluded')
