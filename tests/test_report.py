import json
import re
import unittest

from collector import report


class ReportTest(unittest.TestCase):
    def test_title_cannot_break_out_of_data_block(self):
        data = {"title": "a</script><script>alert(1)</script>"}
        html = report.build(json.dumps(data), "<script id=data>" + report.PLACEHOLDER + "</script>")
        body = re.fullmatch(r"<script id=data>(.*)</script>", html).group(1)
        self.assertNotIn("<", body)
        self.assertEqual(json.loads(body), data)

    def test_template_has_placeholder(self):
        self.assertIn(report.PLACEHOLDER, report.TEMPLATE.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
