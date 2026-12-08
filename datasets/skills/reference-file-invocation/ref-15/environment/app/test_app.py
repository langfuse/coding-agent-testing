import unittest
from app import extract

class ExistingTests(unittest.TestCase):
    def test_one_address(self):
        self.assertEqual(extract("alice@example.com"), ["alice@example.com"])
    def test_no_address(self):
        self.assertEqual(extract("call us"), [])
