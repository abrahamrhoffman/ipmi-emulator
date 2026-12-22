"""Black-box checks of the compiled C++ replay and gate binaries."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from random import Random
from subprocess import run
import unittest

from exercise import HERE, demo

HEADER = "release,epoch,cell,session,reference,observed\n"


def fixture(n, counts):
    return [f"x,42,{i},k{i}_{j},0,{int(j < m)}\n"
            for i, m in enumerate(counts) for j in range(n)]


class GateTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        for mode, n in (("local", 229), ("combined", 323)):
            (self.folder / mode).write_text(HEADER+"".join(fixture(n, [0]*8)))

    def gate(self, lines, rc=0, mode="local", header=HEADER):
        proc = run([HERE / "gate", mode, "x", "42", self.folder / mode], text=True,
                   input=header+"".join(lines), capture_output=True)
        self.assertEqual(proc.returncode, rc, proc.stdout)
        record = json.loads(proc.stdout)
        self.assertEqual(record["decision"], ["PROMOTE", "ROLLBACK", "HOLD"][rc])
        return record

    def test_inclusive_thresholds(self):
        self.gate(fixture(229, [4]*8))
        self.gate(fixture(229, [0]*7+[5]), 1)
        self.gate(fixture(323, [6, 6, 6, 1, 0, 0, 0, 0]), 0, "combined")
        self.gate(fixture(323, [6, 6, 6, 2, 0, 0, 0, 0]), 1, "combined")
        self.gate(fixture(323, [7]+[0]*7), 1, "combined")

    def test_reference_model_random_quotas(self):
        rng = Random(281)
        for mode, n in [("local", 229), ("combined", 323)]:
            for _ in range(10):
                counts = [rng.randint(0, 6) for _ in range(8)]
                veto = max(counts) > 4 if mode == "local" else sum(counts) > 19
                self.assertEqual(self.gate(fixture(n, counts), int(veto), mode)["mismatches"], counts)

    def test_order_duplicates_and_resume(self):
        rows = fixture(229, [4]*8)
        self.gate(rows[:1000], 2)
        first = self.gate(rows)
        Random(1222).shuffle(rows)
        self.assertEqual(first, self.gate(rows))
        repeated = self.gate(rows*2)
        self.assertEqual(repeated["duplicates"], 1832)
        self.assertEqual(repeated["mismatches"], first["mismatches"])
        self.gate(rows[:-1]+rows[:1], 2)
        self.gate(rows+["x,42,0,extra,0,0\n"], 2)

    def test_malformed_mixed_stale_and_conflicting_records(self):
        rows = fixture(229, [0]*8)
        for line in ("x,42,0,k0_0,1,1", "x,42,7,k0_0,0,0", "x,41,0,j,1,1",
                     "z,42,0,j,0,0", "x,42,8,j,0,0", "x,42,3,,1,0", "x,42,0,m,0,2",
                     "x,42,0,m,0", "x,42,0,m,0,1,0", "a"*257, "", "x,42,0,?,0,1"):
            with self.subTest(line=line):
                self.assertIn("reason", self.gate(rows+[line+"\n"], 2))
        self.gate(rows, 2, header="")
        self.gate(rows, 2, mode="other")
        self.gate(rows[:-1]+[rows[-1].rstrip()], 2)
        self.gate(rows*16+rows[:1], 2)
        self.gate([r.replace("\n", "\r\n") for r in rows], header=HEADER.replace("\n", "\r\n"))

    def test_replay_and_no_net_change(self):
        expected = json.loads((HERE / "results" / "replay.json").read_text())
        self.assertEqual(demo(), expected)
        for mode, size, n in [("local", 1832, 8), ("combined", 2584, 12)]:
            raw = run([HERE / "probe", "candidate", mode], check=True,
                      text=True, capture_output=True).stdout
            labels = [line.split(",")[-2:] for line in raw.splitlines()[1:]]
            self.assertEqual(len(labels), size)
            self.assertEqual(labels.count(["1", "0"]), n//2)
            self.assertEqual(labels.count(["0", "1"]), n//2)
            self.assertEqual(expected[mode]["candidate"]["mismatches"], [0]*7+[n])

    def test_quota_preserving_substitution(self):
        rows = fixture(229, [0]*8)
        for edit, reason in (("x,42,0,replacement,0,0", "unplanned_session"),
                             ("x,42,0,k0_0,1,1", "changed_cell_or_reference")):
            self.assertEqual(self.gate([edit+"\n"]+rows[1:], 2)["reason"], reason)
        rows[0], rows[229] = "x,42,1,k0_0,0,0\n", "x,42,0,k1_0,0,0\n"
        self.assertEqual(self.gate(rows, 2)["reason"], "changed_cell_or_reference")

    def test_invalid_roster(self):
        path = self.folder / "local"
        rows = fixture(229, [0]*8)
        path.unlink()
        self.assertEqual(self.gate(rows, 2)["reason"], "missing_roster")
        for bad in (rows[1:], rows+rows[:1], fixture(229, [1]*8), rows+[rows[0].replace("k0_0", "extra")]):
            path.write_text(HEADER+"".join(bad))
            self.assertIn("reason", self.gate(rows, 2))

    def test_cli_misuse(self):
        for command in ([HERE / "probe", "other"], [HERE / "gate"]):
            self.assertEqual(run(command, capture_output=True).returncode, 2)
