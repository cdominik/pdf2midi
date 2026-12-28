import os
import struct
import sys
import tempfile
import unittest
from fractions import Fraction as F

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import pdf2midi as pm

NOTES = """\
title: test
tempo: 60
voices: S B

# ---------------------------------------------------- p1s1
bar 1  3/4  key=1
S:  f#4/4 g4/8 a4/8 b4~/4
B:  R

bar 2
S:  b4/4 c5/8t c5/8t c5/8t d5+f#5/4
B:  g2/2.

bar 3  2/4
S:  r/4 e5/4
B:  g2/4. g2/8  &  d3/2
"""


def load(text):
    with tempfile.NamedTemporaryFile("w", suffix=".notes", delete=False) as f:
        f.write(text)
    return pm.read_notes(f.name), f.name


def slurp(path, mode="r"):
    with open(path, mode) as f:
        return f.read()


class NotesFormat(unittest.TestCase):
    def test_durations_round_trip(self):
        for tok, val in [("1", F(4)), ("2.", F(3)), ("4", F(1)), ("8t", F(1, 3)), ("16", F(1, 4)),
                         ("4..", F(7, 4)), ("=5/4", F(5, 4))]:
            self.assertEqual(pm.parse_dur(tok), val)
            self.assertEqual(pm.dur_token(val), tok)

    def test_pitches(self):
        self.assertEqual(pm.midi_of(pm.parse_pitch("c4")), 60)
        self.assertEqual(pm.midi_of(pm.parse_pitch("bb3")), 58)
        self.assertEqual(pm.midi_of(pm.parse_pitch("f#5")), 78)
        self.assertEqual(pm.pitch_token(pm.parse_pitch("eb4~")), "eb4~")
        self.assertRaises(ValueError, pm.parse_pitch, "h4")

    def test_clean_file_has_no_errors(self):
        score, path = load(NOTES)
        flags = pm.check(score, [])
        os.remove(path)
        self.assertEqual([f for f in flags if f[0] == "E"], [])
        self.assertEqual([b["len"] for b in score["bars"]], [F(3), F(3), F(2)])

    def test_wrong_bar_length_is_flagged(self):
        score, path = load(NOTES.replace("g2/2.", "g2/2"))
        flags = pm.check(score, [])
        os.remove(path)
        self.assertEqual([(f[1], f[2]) for f in flags if f[0] == "E"], [(1, "B")])

    def test_ties_merge_and_midi_is_written(self):
        score, path = load(NOTES)
        pm.check(score, [])
        notes = pm.voice_notes(score, "S", [])
        self.assertIn((F(2), F(4), 71), notes)          # b4 tied over the barline
        self.assertEqual(len([n for n in notes if n[2] == 71]), 1)
        out = path + ".mid"
        pm.write_midi(score, out, [])
        data = slurp(out, "rb")
        os.remove(out)
        os.remove(path)
        self.assertEqual(data[:4], b"MThd")
        self.assertEqual(struct.unpack(">HHH", data[8:14]), (1, 3, pm.PPQ))

    def test_refresh_flags_keeps_everything_else(self):
        text = NOTES.replace("bar 2\n", "bar 2\n#! stale\n# my own remark\n").replace("g2/2.", "g2/2")
        score, path = load(text)
        flags = pm.check(score, [])
        pm.refresh_flags(path, flags)
        new = slurp(path)
        os.remove(path)
        self.assertNotIn("stale", new)
        self.assertIn("# my own remark", new)
        self.assertIn("#! B: adds up to 2 quarter notes, bar has 3", new)


class Images(unittest.TestCase):
    def test_staves_and_systems(self):
        w, h = 400, 400
        rows = [bytearray(b"\xff" * w) for _ in range(h)]

        def staff(top):
            for i in range(5):
                rows[top + 10 * i][50:350] = b"\x00" * 300
        for top in (40, 120, 260):
            staff(top)
        for y in range(40, 161):            # barline joining the first two staves
            rows[y][50] = 0
        pix = b"".join(bytes(r) for r in rows)
        systems = pm.find_systems(w, h, pix)
        self.assertEqual([len(s) for s in systems], [2, 1])
        self.assertAlmostEqual(systems[0][0].il, 10.0)


if __name__ == "__main__":
    unittest.main()
