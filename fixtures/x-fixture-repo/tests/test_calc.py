import unittest

from app import calc, parse


class Calc(unittest.TestCase):
    def test_add(self):
        self.assertEqual(calc.add(2, 3), 5)

    def test_div(self):
        self.assertEqual(calc.div(7, 2), 3.5)


class Parse(unittest.TestCase):
    def test_simple(self):
        self.assertEqual(parse.tokenize('2+3'), [2, '+', 3])

    def test_rejects_letters(self):
        with self.assertRaises(ValueError):
            parse.tokenize('2+x')


if __name__ == '__main__':
    unittest.main()
