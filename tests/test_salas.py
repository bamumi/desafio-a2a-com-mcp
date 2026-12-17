from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "servidor-mcp"))
from salas import RegraDaSala, Salas


class TestSalas(unittest.TestCase):
    def setUp(self):
        self.s = Salas()
        self.a = "2026-11-03T14:00:00-03:00"
        self.b = "2026-11-03T15:00:00-03:00"

    def test_conflicts(self):
        ini, end = self.s.intervalo("sala-garagem", self.a, self.b)
        self.assertEqual(self.s.conflitos("sala-garagem", ini, end)[0]["id"], "res-0001")

    def test_alternatives(self):
        ini, end = self.s.intervalo("sala-garagem", self.a, self.b)
        self.assertEqual(self.s.alternativas("sala-garagem", ini, end), ["sala-fusca", "sala-mirante"])

    def test_concurrent_reservations(self):
        with ThreadPoolExecutor() as pool:
            res = list(pool.map(lambda i: self.s.gravar("sala-aquario", self.a, self.b, str(i)), range(12)))
        self.assertEqual(sum(x is not None for x in res), 1)

    def test_policy(self):
        for start, finish, fragment in [
            ("07", "08", "Fora da janela"), ("09", "09", "Intervalo invalido"),
            ("10", "13", "Duracao acima do limite")
        ]:
            with self.subTest(start=start, finish=finish):
                with self.assertRaisesRegex(RegraDaSala, fragment):
                    self.s.intervalo("sala-aquario", f"2026-11-03T{start}:00:00-03:00", f"2026-11-03T{finish}:00:00-03:00")

    def test_policy_version(self):
        self.assertEqual(self.s.versao, "2026-11-01")


if __name__ == "__main__":
    unittest.main()
