import unittest
import engine
from review_citation import assess


class ReviewTests(unittest.TestCase):
    def setUp(self):
        result,snap=engine.search({'query':'temperature'},[dict(url='https://sample.example/guide',text='Operating temperature is 20 degrees.')])
        e=result['evidence'][0]
        self.packet=dict(evidence=e,snapshot=snap[e['id']])

    def test_manual_label_separate(self):
        r=assess(self.packet,'It works at 30 degrees','insufficient','No range is given.')
        self.assertEqual(r['automated']['support'],'not_checked')
        self.assertEqual(r['human_review']['decision'],'insufficient')
        self.assertTrue(r['citation']['untrusted'])

    def test_refuses_mismatch(self):
        with self.assertRaises(ValueError):
            assess(self.packet,'claim','supported','reason','invented text')
        self.packet['snapshot']+=' changed'
        with self.assertRaises(ValueError):
            assess(self.packet,'claim','supported','reason')

    def test_refuses_empty_rationale(self):
        with self.assertRaises(ValueError):
            assess(self.packet,'claim','supported',' ')
