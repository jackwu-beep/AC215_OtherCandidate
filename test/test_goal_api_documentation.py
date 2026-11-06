from pathlib import Path
import re
import unittest

from test import test_purchase_goal_api as fixtures


class GoalAPIDocumentationTests(unittest.TestCase):
    def test_readme_methods_and_paths_exist_in_the_running_openapi_contract(self):
        base=fixtures.GoalAPITests();base.setUp()
        try:
            schema=base.client.get('/openapi.json').json()
            normalize=lambda path:re.sub(r'\{[^}]+\}','{}',path)
            routes={normalize(path):methods for path,methods in schema['paths'].items()}
            text=(Path(__file__).resolve().parents[1]/'README.md').read_text()
            documented=re.findall(r'`(GET|POST|PUT|DELETE|PATCH) (/v1/[^`\s]+)`',text)
            self.assertGreaterEqual(len(documented),10)
            for method,path in documented:
                with self.subTest(method=method,path=path):
                    self.assertIn(normalize(path),routes)
                    self.assertIn(method.lower(),routes[normalize(path)])
        finally:
            base.tearDown()
