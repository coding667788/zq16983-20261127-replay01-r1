"""Deterministic synthetic board generation."""

from __future__ import annotations

import json
import unittest

import fixtures as fx
from branchpublish.checker import Checker, liveness
from branchpublish.engine import Engine
from branchpublish.generate import generate
from branchpublish.model import parse_board


class GeneratorTests(unittest.TestCase):
    def test_generation_is_deterministic(self):
        a = generate(7)
        b = generate(7)
        self.assertEqual(json.dumps(a, sort_keys=True), json.dumps(b, sort_keys=True))

    def test_different_seeds_differ(self):
        self.assertNotEqual(generate(1)["blocks"], generate(2)["blocks"])

    def test_generated_boards_parse(self):
        for seed in range(8):
            board = parse_board(generate(seed))
            self.assertEqual(len(board.domains) >= 2, True)

    def test_generated_boards_are_well_formed_and_pass(self):
        for seed in range(8):
            board = parse_board(generate(seed))
            engine = Engine(board)
            result = Checker(board, engine).check(recovery_depth=1)
            self.assertTrue(result.ok, msg=f"seed {seed}: {result.witness}")
            live = liveness(board, engine)
            self.assertTrue(all(v["satisfied"] for v in live.values()), msg=f"seed {seed}")

    def test_respects_limits(self):
        board = parse_board(generate(0, ops=18, groups=8))
        self.assertEqual(len(board.ops), 18)
        self.assertEqual(len(board.groups), 8)

    def test_bad_domain_count_is_rejected_downstream(self):
        doc = generate(0, domains=1)
        with self.assertRaises(Exception):
            parse_board(doc)


if __name__ == "__main__":
    unittest.main()
