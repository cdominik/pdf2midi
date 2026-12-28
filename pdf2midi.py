#!/usr/bin/env python3
"""pdf2midi - turn engraved choral sheet music (PDF) into rehearsal MIDI files.

Pipeline:  PDF --pdftoppm--> page images --(cut into systems, unwanted
staves removed)--> Audiveris (optical music recognition) --> MusicXML
--> a plain-text ".notes" file you can proofread and correct --> MIDI.

Only the Python standard library is needed, plus the external programs
pdftoppm (poppler) and Audiveris.  See README.md.
"""
import argparse
import collections
import glob
import os
import re
import shutil
import struct
import subprocess
import sys
import zipfile
import zlib
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction as F

VERSION = "0.1"

# ----------------------------------------------------------------------------
# Images: read PGM, find staves and systems, write PNG
# ----------------------------------------------------------------------------

_BW = bytes(1 if i < 140 else 0 for i in range(256))


def read_pgm(path):
    with open(path, "rb") as f:
        data = f.read()
    m = re.match(rb"P5\s+(?:#[^\n]*\n\s*)*(\d+)\s+(\d+)\s+(\d+)\s", data)
    if not m:
        raise SystemExit("not a binary PGM file: %s" % path)
    w, h = int(m.group(1)), int(m.group(2))
    return w, h, data[m.end():m.end() + w * h]


def write_png(path, w, h, pix):
    def chunk(tag, body):
        return (struct.pack(">I", len(body)) + tag + body +
                struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF))
    raw = b"".join(b"\x00" + pix[y * w:(y + 1) * w] for y in range(h))
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n")
        f.write(chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0)))
        f.write(chunk(b"IDAT", zlib.compress(raw, 6)))
        f.write(chunk(b"IEND", b""))


class Staff(object):
    def __init__(self, lines, x0, x1):
        self.top, self.bottom = lines[0], lines[4]
        self.il = (lines[4] - lines[0]) / 4.0
        self.x0, self.x1 = x0, x1


def _longest_run(row):
    """(start, end) of the longest run of black pixels in a 0/1 row."""
    best = (0, 0)
    pos = 0
    for seg in row.split(b"\x00"):
        if len(seg) > best[1] - best[0]:
            best = (pos, pos + len(seg))
        pos += len(seg) + 1
    return best


def find_staves(w, h, pix):
    counts = [pix[y * w:(y + 1) * w].translate(_BW).count(1) for y in range(h)]
    thr = 0.35 * w
    lines = []
    y = 0
    while y < h:
        if counts[y] > thr:
            y0 = y
            while y < h and counts[y] > thr:
                y += 1
            lines.append((y0 + y - 1) / 2.0)
        else:
            y += 1
    staves = []
    i = 0
    while i + 4 < len(lines):
        g = lines[i:i + 5]
        d = [g[j + 1] - g[j] for j in range(4)]
        if max(d) - min(d) <= max(2.0, 0.25 * min(d)):
            yy = int(round(g[0]))
            x0, x1 = _longest_run(pix[yy * w:(yy + 1) * w].translate(_BW))
            staves.append(Staff(g, x0, x1))
            i += 5
        else:
            i += 1
    return staves


def _connected(w, pix, a, b):
    """True if a vertical line joins staff a to staff b at their left edge."""
    y0, y1 = int(a.bottom) + 2, int(b.top) - 2
    if y1 <= y0:
        return True
    x0 = max(0, int(a.x0 - 3 * a.il))
    x1 = min(w, int(a.x0 + 3 * a.il))
    col = [0] * (x1 - x0)
    for y in range(y0, y1):
        seg = pix[y * w + x0:y * w + x1].translate(_BW)
        for i, v in enumerate(seg):
            if v:
                col[i] += 1
    return max(col) >= 0.9 * (y1 - y0)


def find_systems(w, h, pix, per_system=0):
    staves = find_staves(w, h, pix)
    if per_system:
        return [staves[i:i + per_system] for i in range(0, len(staves), per_system)]
    systems = []
    for i, st in enumerate(staves):
        if i and _connected(w, pix, staves[i - 1], st):
            systems[-1].append(st)
        else:
            systems.append([st])
    return systems


def crop_bounds(systems, k, a, b, h):
    """Rows (y0, y1) holding staves a..b-1 of system k."""
    sysk = systems[k]
    first, last = sysk[a], sysk[b - 1]
    il = first.il
    if a:
        y0 = first.top - 0.4 * (first.top - sysk[a - 1].bottom)
    else:
        y0 = first.top - 10 * il
        if k:
            prev_bottom = systems[k - 1][-1].bottom
            y0 = max(y0, (prev_bottom + first.top) / 2.0)
    y0 = max(0, int(y0))
    if b < len(sysk):
        y1 = last.bottom + 0.6 * (sysk[b].top - last.bottom)
    else:
        y1 = last.bottom + 10 * il
        if k + 1 < len(systems):
            y1 = min(y1, (last.bottom + systems[k + 1][0].top) / 2.0)
    return y0, min(h, int(y1))


# ----------------------------------------------------------------------------
# External programs
# ----------------------------------------------------------------------------

def find_audiveris():
    cands = [os.environ.get("AUDIVERIS"),
             "/Applications/Audiveris.app/Contents/MacOS/Audiveris",
             os.path.expanduser("~/Applications/Audiveris.app/Contents/MacOS/Audiveris"),
             shutil.which("Audiveris"), shutil.which("audiveris"),
             "/opt/audiveris/bin/Audiveris"]
    for c in cands:
        if c and os.path.exists(c):
            return c
    raise SystemExit("Audiveris not found. Run `make install`, or set AUDIVERIS=/path/to/Audiveris")


def render_pages(pdf, first, last, dpi, outdir):
    if not shutil.which("pdftoppm"):
        raise SystemExit("pdftoppm not found (install poppler; `make install` does this)")
    for old in glob.glob(os.path.join(outdir, "pg-*.pgm")):
        os.remove(old)
    cmd = ["pdftoppm", "-r", str(dpi), "-gray", "-f", str(first), "-l", str(last),
           pdf, os.path.join(outdir, "pg")]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    out = {}
    for p in sorted(glob.glob(os.path.join(outdir, "pg-*.pgm"))):
        out[int(re.search(r"pg-(\d+)\.pgm$", p).group(1))] = p
    return out


def run_audiveris(images, outdir, jobs):
    exe = find_audiveris()
    todo = [im for im in images
            if not glob.glob(os.path.join(outdir, os.path.splitext(os.path.basename(im))[0] + "*.mxl"))]
    if not todo:
        return
    jobs = max(1, min(jobs, len(todo)))
    chunks = [todo[i::jobs] for i in range(jobs)]

    def work(i):
        with open(os.path.join(outdir, "audiveris-%d.log" % i), "ab") as log:
            subprocess.run([exe, "-batch", "-export", "-output", outdir, "--"] + chunks[i],
                           stdout=log, stderr=subprocess.STDOUT)
    with ThreadPoolExecutor(jobs) as ex:
        list(ex.map(work, range(jobs)))


# ----------------------------------------------------------------------------
# Music model
#
# A score is a list of bars.  A bar is a dict:
#   ts    (beats, beat_type) or None       key   fifths or None
#   len   length in quarter notes (Fraction) or None if not yet known
#   src   where it came from ("p3s1")
#   voices {name: [layer, ...]}; a layer is a list of events
# An event is a dict: kind 'n' (note/chord), 'r' (rest), 's' (skip), 'R'
# (whole-bar rest), 'dur' in quarter notes, and for notes 'pitches', a list of
# [step, alter, octave, tied].
# ----------------------------------------------------------------------------

STEP_PC = dict(C=0, D=2, E=4, F=5, G=7, A=9, B=11)
SHARPS, FLATS = "FCGDAEB", "BEADGCF"


def midi_of(p):
    return 12 * (p[2] + 1) + STEP_PC[p[0]] + p[1]


def key_alter(fifths, step):
    if fifths > 0 and step in SHARPS[:fifths]:
        return 1
    if fifths < 0 and step in FLATS[:-fifths]:
        return -1
    return 0


def load_musicxml(path):
    if zipfile.is_zipfile(path):
        z = zipfile.ZipFile(path)
        name = None
        try:
            cont = ET.fromstring(z.read("META-INF/container.xml"))
            for rf in cont.iter():
                if rf.tag.endswith("rootfile"):
                    name = rf.get("full-path")
                    break
        except KeyError:
            pass
        if not name:
            name = [n for n in z.namelist() if not n.startswith("META-INF") and n.endswith("xml")][0]
        return ET.fromstring(z.read(name))
    return ET.parse(path).getroot()


def parse_musicxml(root):
    """Return (parts, tempo): each part is a dict(name, measures)."""
    names = {sp.get("id"): (sp.findtext("part-name") or "").strip() for sp in root.iter("score-part")}
    tempo = None
    for el in root.iter("per-minute"):
        try:
            tempo = float(el.text)
            break
        except (TypeError, ValueError):
            pass
    if tempo is None:
        for el in root.iter("sound"):
            if el.get("tempo"):
                tempo = float(el.get("tempo"))
                break
    parts = []
    for part in root.findall("part"):
        div = 1
        measures = []
        for m in part.findall("measure"):
            mm = dict(num=m.get("number"), implicit=m.get("implicit") == "yes", ts=None, key=None,
                      clefs=[], layers=collections.OrderedDict(), repeat=False)
            cur = F(0)
            last_on = F(0)
            last_ev = None
            for e in m:
                if e.tag == "attributes":
                    d = e.findtext("divisions")
                    if d:
                        div = int(d)
                    t = e.find("time")
                    if t is not None and (t.findtext("beats") or "").isdigit():
                        mm["ts"] = (int(t.findtext("beats")), int(t.findtext("beat-type")))
                    k = e.find("key")
                    if k is not None and k.findtext("fifths") not in (None, "null"):
                        try:
                            mm["key"] = int(k.findtext("fifths"))
                        except ValueError:
                            pass
                    c = e.find("clef")
                    if c is not None:
                        mm["clefs"].append((cur, c.findtext("sign"), int(c.findtext("clef-octave-change") or 0)))
                elif e.tag == "barline":
                    if e.find("repeat") is not None:
                        mm["repeat"] = True
                elif e.tag == "backup":
                    cur -= F(int(e.findtext("duration")), div)
                elif e.tag == "forward":
                    cur += F(int(e.findtext("duration")), div)
                elif e.tag == "note":
                    if e.find("grace") is not None:
                        continue
                    dur = F(int(e.findtext("duration") or 0), div)
                    voice = e.findtext("voice") or "1"
                    layer = mm["layers"].setdefault(voice, [])
                    p = e.find("pitch")
                    chord = e.find("chord") is not None
                    if p is not None:
                        pit = [p.findtext("step"), int(float(p.findtext("alter") or 0)), int(p.findtext("octave")),
                               any(t.get("type") == "start" for t in e.findall("tie")),
                               e.find("accidental") is not None]
                        if chord and last_ev is not None and last_ev["kind"] == "n":
                            last_ev["pitches"].append(pit)
                            continue
                        last_ev = dict(kind="n", on=cur, dur=dur, pitches=[pit])
                    else:
                        r = e.find("rest")
                        whole = r is not None and r.get("measure") == "yes"
                        last_ev = dict(kind="R" if whole else "r", on=cur, dur=dur)
                    layer.append(last_ev)
                    last_on = cur
                    cur += dur
            measures.append(mm)
        parts.append(dict(name=names.get(part.get("id"), ""), measures=measures))
    return parts, tempo


def fix_keys(parts, notes):
    """Parts of one system must share the key signature: outvote the odd one."""
    keys = [p["measures"][0]["key"] for p in parts if p["measures"]]
    known = [k for k in keys if k is not None]
    if not known:
        return None
    major = collections.Counter(known).most_common(1)[0][0]
    for pi, p in enumerate(parts):
        if not p["measures"] or p["measures"][0]["key"] == major:
            continue
        notes.append("staff %d: key signature read as %s, other staves say %s; pitches re-derived"
                     % (pi + 1, p["measures"][0]["key"], major))
        key = major
        for mi, m in enumerate(p["measures"]):
            if mi and m["key"] is not None:
                break  # a real key change later on: leave the rest alone
            m["key"] = major if mi == 0 else m["key"]
            seen = set()
            evs = sorted((ev for layer in m["layers"].values() for ev in layer if ev["kind"] == "n"),
                         key=lambda ev: ev["on"])
            for ev in evs:
                for pit in ev["pitches"]:
                    if pit[4]:
                        seen.add((pit[0], pit[2]))
                    elif (pit[0], pit[2]) not in seen:
                        pit[1] = key_alter(key, pit[0])
    return major


def layers_to_events(m, octave_shift_for_plain_g, clef_state):
    """Turn one parsed measure into clean layers; fill holes with skips."""
    out = []
    clefs = sorted(m["clefs"])
    for layer in m["layers"].values():
        evs = sorted(layer, key=lambda ev: ev["on"])
        res = []
        pos = F(0)
        for ev in evs:
            if ev["on"] > pos:
                res.append(dict(kind="s", dur=ev["on"] - pos))
            for c in clefs:
                if c[0] <= ev["on"]:
                    clef_state[0] = c
            new = dict(kind=ev["kind"], dur=ev["dur"])
            if ev["kind"] == "n":
                shift = octave_shift_for_plain_g if (clef_state[0] and clef_state[0][1] == "G"
                                                     and clef_state[0][2] == 0) else 0
                new["pitches"] = [[p[0], p[1], p[2] + shift, p[3]] for p in ev["pitches"]]
            res.append(new)
            pos = max(pos, ev["on"] + ev["dur"])
        if res:
            out.append(res)
    for c in clefs:
        clef_state[0] = c
    return out


def stitch(system_files, voices, opts, log):
    """Join per-system MusicXML files into one score."""
    bars = []
    tempo = None
    ts = None
    for src, path in system_files:
        if not path:
            log.append(("E", None, None, "%s: Audiveris produced no output for this system" % src))
            continue
        parts, t = parse_musicxml(load_musicxml(path))
        if tempo is None:
            tempo = t
        parts = [p for p in parts if p["measures"]]
        names = system_voices(src, len(parts), voices, opts, log)
        notes = []
        key = fix_keys(parts, notes)
        for n in notes:
            log.append(("W", None, None, "%s: %s" % (src, n)))
        nums = []
        for p in parts:
            for m in p["measures"]:
                if m["num"] not in nums:
                    nums.append(m["num"])

        def numkey(s):
            mo = re.match(r"\d+", s or "")
            return (int(mo.group()) if mo else 0, s)
        nums.sort(key=numkey)
        clef_states = [[None] for _ in parts]
        sysbars = []
        for num in nums:
            ms = [next((m for m in p["measures"] if m["num"] == num), None) for p in parts]
            tsv = [m["ts"] for m in ms if m is not None and m["ts"]]
            if tsv:
                ts = collections.Counter(tsv).most_common(1)[0][0]
            kv = [m["key"] for m in ms if m is not None and m["key"] is not None]
            if kv and sysbars:
                key = collections.Counter(kv).most_common(1)[0][0]
            bar = dict(ts=ts, key=key, len=None, src=src, voices=collections.OrderedDict(),
                       repeat=any(m is not None and m["repeat"] for m in ms),
                       implicit=any(m is not None and m["implicit"] for m in ms))
            for pi, (p, m) in enumerate(zip(parts, ms)):
                name = names[pi]
                if name is None:
                    continue
                if m is None:
                    bar["voices"][name] = [[dict(kind="?", dur=F(0))]]
                    continue
                shift = -1 if (opts.tenor_fix and name[:1].upper() == "T") else 0
                layers = layers_to_events(m, shift, clef_states[pi])
                bar["voices"][name] = layers or [[dict(kind="R", dur=F(0))]]
            sysbars.append(bar)
        # a trailing bar with no music in any staff is a courtesy signature
        while sysbars and all(l == [[dict(kind="R", dur=F(0))]] and True for l in sysbars[-1]["voices"].values()) \
                and len(sysbars) > 1 and _courtesy(parts, nums[len(sysbars) - 1]):
            sysbars.pop()
        bars.extend(sysbars)
    allv = []
    for b in bars:
        for v in b["voices"]:
            if v not in allv:
                allv.append(v)
    order = [v for v in voices if v in allv] + [v for v in allv if v not in voices]
    return dict(title=opts.title or "", tempo=opts.tempo or tempo, voices=order, bars=bars)


def _courtesy(parts, num):
    for p in parts:
        for m in p["measures"]:
            if m["num"] == num and m["layers"]:
                return False
    return True


def system_voices(src, n, voices, opts, log):
    over = opts.system_map.get(src)
    if over:
        names = over
    elif voices and n == len(voices):
        names = voices
    elif not voices:
        names = {4: ["S", "A", "T", "B"]}.get(n, ["V%d" % (i + 1) for i in range(n)])
    else:
        log.append(("E", None, None, "%s has %d staves but %d voices are expected (%s); "
                    "tell me which with --system %s=NAME,NAME,..." % (src, n, len(voices), ",".join(voices), src)))
        names = ["%s?%d" % (src, i + 1) for i in range(n)]
    names = [None if x in ("-", "") else x for x in names]
    if len(names) != n:
        log.append(("E", None, None, "%s: --system lists %d names for %d staves" % (src, len(names), n)))
        names = (names + [None] * n)[:n]
    return names


# ----------------------------------------------------------------------------
# The .notes text format
# ----------------------------------------------------------------------------

_BASES = [(F(8), "0"), (F(4), "1"), (F(2), "2"), (F(1), "4"), (F(1, 2), "8"),
          (F(1, 4), "16"), (F(1, 8), "32"), (F(1, 16), "64")]
_MODS = [(F(1), ""), (F(3, 2), "."), (F(7, 4), ".."), (F(2, 3), "t"), (F(1), "")]


def dur_token(d):
    for base, name in _BASES:
        for mult, suf in _MODS:
            if base * mult == d:
                return name + suf
    return "=%s" % d


def parse_dur(tok):
    if tok.startswith("="):
        return F(tok[1:])
    mo = re.match(r"^(\d+)(\.{0,2})(t?)$", tok)
    if not mo:
        raise ValueError("bad duration '%s'" % tok)
    base = dict((n, b) for b, n in _BASES).get(mo.group(1))
    if base is None:
        raise ValueError("bad duration '%s'" % tok)
    d = base * {"": F(1), ".": F(3, 2), "..": F(7, 4)}[mo.group(2)]
    return d * F(2, 3) if mo.group(3) else d


def pitch_token(p):
    acc = "#" * p[1] if p[1] > 0 else "b" * -p[1]
    return "%s%s%d%s" % (p[0].lower(), acc, p[2], "~" if p[3] else "")


def parse_pitch(tok):
    mo = re.match(r"^([a-gA-G])(#{1,2}|b{1,2})?(-?\d)(~?)$", tok)
    if not mo:
        raise ValueError("bad pitch '%s'" % tok)
    acc = mo.group(2) or ""
    return [mo.group(1).upper(), len(acc) if acc.startswith("#") else -len(acc), int(mo.group(3)), bool(mo.group(4))]


def event_token(ev):
    if ev["kind"] == "R":
        return "R"
    if ev["kind"] == "?":
        return "?"
    if ev["kind"] in "rs":
        return "%s/%s" % (ev["kind"], dur_token(ev["dur"]))
    return "%s/%s" % ("+".join(pitch_token(p) for p in ev["pitches"]), dur_token(ev["dur"]))


def parse_event(tok):
    if tok == "R":
        return dict(kind="R", dur=F(0))
    if tok == "?":
        return dict(kind="?", dur=F(0))
    tie_all = tok.endswith("~")
    if tie_all:
        tok = tok[:-1]
    if "/" not in tok:
        raise ValueError("'%s' has no /duration" % tok)
    head, d = tok.split("/", 1)
    dur = parse_dur(d)
    if head in ("r", "s"):
        return dict(kind=head, dur=dur)
    pitches = [parse_pitch(x) for x in head.split("+")]
    if tie_all:
        for p in pitches:
            p[3] = True
    return dict(kind="n", dur=dur, pitches=pitches)


HEADER = """\
# pdf2midi notes file.  Correct it against the score, then run
#     pdf2midi midi THIS_FILE
# One block per bar, one line per voice.  A note is pitch/length:
#   pitch   c4 = middle C, f#4, bb3 (B flat), sounding pitch: key signature
#           and earlier accidentals in the bar are already applied
#   length  1 whole, 2 half, 4 quarter, 8, 16, 32; dot = dotted (4.),
#           t = triplet (8t), =3/8 = any length in quarter notes
#   r/4 rest, R whole-bar rest, c4+e4/2 chord, ~ after a note = tied to next
#   a second line of music on the same staff follows after &
#   s/4 is a hole the recogniser left, ? is a bar it lost: fix both
# On a bar line: 3/4 new time signature, key=-2 new key signature (flats
# negative), tempo=60 new tempo, len=5 length in quarter notes of a bar
# without time signature.  The bar number is yours to choose (an upbeat
# can be bar 0); bars are played in the order they stand in the file.
# Lines starting with #! are warnings from the checker; `pdf2midi midi`
# replaces them on every run and changes nothing else in this file.
"""


def write_notes(score, flags, path):
    byb = collections.defaultdict(list)
    for sev, bi, voice, msg in flags:
        if bi is not None:
            byb[bi].append("#! %s%s" % ((voice + ": ") if voice else "", msg))
    out = [HEADER]
    out.append("title: %s" % score["title"])
    out.append("tempo: %s" % (("%g" % score["tempo"]) if score["tempo"] else "72"))
    out.append("voices: %s" % " ".join(score["voices"]))
    width = max([len(v) for v in score["voices"]] + [1])
    ts = key = src = None
    for bi, bar in enumerate(score["bars"]):
        out.append("")
        if bar["src"] != src:
            src = bar["src"]
            out.append("# ---------------------------------------------------- %s" % src)
        head = "bar %d" % (bi + 1)
        if bar["ts"] != ts and bar["ts"]:
            head += "  %d/%d" % bar["ts"]
        ts = bar["ts"]
        if bar["key"] != key and bar["key"] is not None:
            head += "  key=%d" % bar["key"]
        key = bar["key"]
        if bar.get("len") is not None and bar.get("fixed_len"):
            head += "  len=%s" % bar["len"]
        out.append(head)
        out.extend(byb.get(bi, []))
        for v in score["voices"]:
            if v in bar["voices"]:
                out.append("%-*s  %s" % (width + 1, v + ":", "  &  ".join(
                    " ".join(event_token(e) for e in layer) for layer in bar["voices"][v])))
    with open(path, "w") as f:
        f.write("\n".join(out) + "\n")


def refresh_flags(path, flags):
    """Replace the #! warning lines of an existing .notes file, touching nothing else."""
    byb = collections.defaultdict(list)
    for sev, bi, voice, msg in flags:
        if bi is not None:
            byb[bi].append("#! %s%s\n" % ((voice + ": ") if voice else "", msg))
    with open(path) as f:
        lines = [l for l in f if not l.lstrip().startswith("#!")]
    out = []
    bi = -1
    for l in lines:
        out.append(l)
        if l.startswith("bar"):
            bi += 1
            out.extend(byb.get(bi, []))
    with open(path) as f:
        same = f.readlines() == out
    if not same:
        with open(path, "w") as f:
            f.writelines(out)


def read_notes(path):
    score = dict(title="", tempo=None, voices=[], bars=[])
    ts = key = None
    src = ""
    bar = None
    errors = []
    with open(path) as f:
        for ln, line in enumerate(f, 1):
            s = line.strip()
            mo = re.match(r"^# -+ (\S+)$", s)
            if mo:
                src = mo.group(1)
            if not s or s.startswith("#"):
                continue
            mo = re.match(r"^(title|tempo|voices):\s*(.*)$", s)
            if mo and bar is None:
                k, v = mo.groups()
                if k == "title":
                    score["title"] = v
                elif k == "tempo":
                    score["tempo"] = float(v)
                else:
                    score["voices"] = v.split()
                continue
            if s.startswith("bar"):
                bar = dict(ts=ts, key=key, len=None, src=src, voices=collections.OrderedDict(), line=ln)
                toks = s.split()
                if len(toks) > 1 and re.match(r"^-?\d+$", toks[1]):
                    bar["num"] = int(toks[1])
                for tok in toks[2:]:
                    if re.match(r"^\d+/\d+$", tok):
                        ts = tuple(int(x) for x in tok.split("/"))
                        bar["ts"] = ts
                    elif tok.startswith("key="):
                        key = int(tok[4:])
                        bar["key"] = key
                    elif tok.startswith("tempo="):
                        bar["tempo"] = float(tok[6:])
                    elif tok.startswith("len="):
                        bar["len"] = F(tok[4:])
                        bar["fixed_len"] = True
                    else:
                        errors.append("line %d: don't understand '%s'" % (ln, tok))
                score["bars"].append(bar)
                continue
            mo = re.match(r"^(\S+):\s*(.*)$", s)
            if not mo or bar is None:
                errors.append("line %d: don't understand '%s'" % (ln, s))
                continue
            name, body = mo.groups()
            body = body.split(" #")[0]
            if name not in score["voices"]:
                score["voices"].append(name)
            layers = []
            for part in body.split("&"):
                layer = []
                for tok in part.split():
                    try:
                        layer.append(parse_event(tok))
                    except ValueError as e:
                        errors.append("line %d: %s" % (ln, e))
                if layer:
                    layers.append(layer)
            bar["voices"][name] = layers or [[dict(kind="R", dur=F(0))]]
    if errors:
        raise SystemExit("%s:\n  " % path + "\n  ".join(errors))
    return score


# ----------------------------------------------------------------------------
# Checks
# ----------------------------------------------------------------------------

RANGES = dict(S=(57, 84), A=(52, 79), T=(45, 72), B=(36, 65))


def layer_len(layer):
    return sum((e["dur"] for e in layer), F(0))


def check(score, flags):
    """Work out bar lengths and append (severity, bar, voice, message) flags."""
    prev = {}
    for bi, bar in enumerate(score["bars"]):
        lens = {}
        for v, layers in bar["voices"].items():
            if any(e["kind"] in "R?" for l in layers for e in l):
                continue
            lens[v] = max(layer_len(l) for l in layers)
        if bar.get("fixed_len"):
            exp = bar["len"]
        elif bar["ts"]:
            exp = F(bar["ts"][0] * 4, bar["ts"][1])
            vals = list(lens.values())
            common = collections.Counter(vals).most_common(1)[0] if vals else None
            if common and common[0] != exp and common[1] == len(vals) and len(vals) > 1:
                edge = bi == 0 or bi == len(score["bars"]) - 1 or bar.get("implicit")
                if edge and common[0] < exp:
                    exp = common[0]  # pickup or closing bar
                else:
                    flags.append(("W", bi, None, "every voice is %s quarter notes long but the time signature "
                                  "says %s: missed time signature change?" % (common[0], exp)))
                    exp = common[0]
        else:
            vals = list(lens.values())
            exp = collections.Counter(vals).most_common(1)[0][0] if vals else F(4)
        bar["len"] = exp
        for v, layers in bar["voices"].items():
            for li, layer in enumerate(layers):
                kinds = [e["kind"] for e in layer]
                if "?" in kinds:
                    flags.append(("E", bi, v, "bar was lost in recognition, enter it by hand"))
                    continue
                if "R" in kinds:
                    if len(layer) > 1:
                        flags.append(("E", bi, v, "R must stand alone"))
                    continue
                if "s" in kinds:
                    flags.append(("E", bi, v, "hole (s/..) left by the recogniser"))
                ll = layer_len(layer)
                if ll != exp and not (li > 0 and ll < exp):
                    flags.append(("E", bi, v, "adds up to %s quarter notes, bar has %s" % (ll, exp)))
            lo, hi = RANGES.get(v[:1].upper(), (0, 127))
            for layer in layers:
                for e in layer:
                    if e["kind"] != "n":
                        continue
                    ms = [midi_of(p) for p in e["pitches"]]
                    if min(ms) < lo or max(ms) > hi:
                        flags.append(("W", bi, v, "%s is outside the usual range of this voice"
                                      % "+".join(pitch_token(p).rstrip("~") for p in e["pitches"])))
                    if len(layers) == 1 and len(ms) == 1:
                        if v in prev and abs(ms[0] - prev[v]) > 12:
                            flags.append(("W", bi, v, "leap of more than an octave to %s"
                                          % pitch_token(e["pitches"][0]).rstrip("~")))
                        prev[v] = ms[0]
        if bar.get("repeat"):
            flags.append(("W", bi, None, "repeat sign or volta here: repeats are not played out"))
    return flags


# ----------------------------------------------------------------------------
# MIDI
# ----------------------------------------------------------------------------

PPQ = 480
LONG_NAMES = dict(S="Soprano", A="Alto", T="Tenor", B="Bass")


def _vlq(n):
    out = [n & 127]
    n >>= 7
    while n:
        out.append((n & 127) | 128)
        n >>= 7
    return bytes(reversed(out))


def _track(events):
    """events: list of (tick, order, bytes)."""
    events.sort(key=lambda e: (e[0], e[1]))
    out = bytearray()
    t = 0
    for tick, _, data in events:
        out += _vlq(tick - t) + data
        t = tick
    out += b"\x00\xff\x2f\x00"
    return b"MTrk" + struct.pack(">I", len(out)) + bytes(out)


def _meta(kind, data):
    return bytes([0xFF, kind]) + _vlq(len(data)) + data


def long_name(v):
    mo = re.match(r"^([SATB])(\d?)$", v)
    if mo:
        return LONG_NAMES[mo.group(1)] + ((" " + mo.group(2)) if mo.group(2) else "")
    return v


def voice_notes(score, v, flags):
    """[(start, end, midi)] in quarter notes, ties merged."""
    raw = []
    t = F(0)
    for bi, bar in enumerate(score["bars"]):
        for layer in bar["voices"].get(v, []):
            pos = t
            for e in layer:
                if e["kind"] == "n":
                    for p in e["pitches"]:
                        raw.append([pos, pos + e["dur"], midi_of(p), p[3], bi])
                pos += e["dur"]
        t += bar["len"]
    raw.sort(key=lambda n: (n[0], n[2]))
    starts = collections.defaultdict(list)
    for n in raw:
        starts[(n[0], n[2])].append(n)
    dead = set()
    for n in raw:
        if id(n) in dead:
            continue
        while n[3]:
            nxt = [m for m in starts.get((n[1], n[2]), []) if id(m) not in dead]
            if not nxt:
                flags.append(("W", n[4], v, "tie from %s leads to no note of the same pitch" %
                              pitch_name(n[2])))
                break
            dead.add(id(nxt[0]))
            n[1], n[3] = nxt[0][1], nxt[0][3]
    return [(n[0], n[1], n[2]) for n in raw if id(n) not in dead]


def pitch_name(m):
    return "c c# d eb e f f# g ab a bb b".split()[m % 12] + str(m // 12 - 1)


def write_midi(score, path, flags, program=0, only=None):
    tick = lambda q: int(round(q * PPQ))
    cond = [(0, 0, _meta(3, (score["title"] or "").encode("utf-8"))),
            (0, 1, _meta(0x51, struct.pack(">I", int(60000000 / (score["tempo"] or 72)))[1:]))]
    t = F(0)
    ts = key = None
    for bar in score["bars"]:
        if bar["ts"] and bar["ts"] != ts:
            ts = bar["ts"]
            cond.append((tick(t), 2, _meta(0x58, bytes([ts[0], ts[1].bit_length() - 1, 24, 8]))))
        if bar["key"] is not None and bar["key"] != key:
            key = bar["key"]
            cond.append((tick(t), 3, _meta(0x59, struct.pack(">bB", key, 0))))
        if bar.get("tempo"):
            cond.append((tick(t), 4, _meta(0x51, struct.pack(">I", int(60000000 / bar["tempo"]))[1:])))
        t += bar["len"]
    tracks = [_track(cond)]
    chan = 0
    for v in score["voices"]:
        if only and v not in only:
            continue
        ch = chan if chan < 9 else chan + 1
        chan += 1
        ev = [(0, 0, _meta(3, long_name(v).encode("utf-8"))), (0, 1, bytes([0xC0 | ch, program]))]
        for s, e, m in voice_notes(score, v, flags):
            ev.append((tick(s), 3, bytes([0x90 | ch, m, 80])))
            ev.append((tick(e), 2, bytes([0x80 | ch, m, 0])))
        tracks.append(_track(ev))
    with open(path, "wb") as f:
        f.write(b"MThd" + struct.pack(">IHHH", 6, 1, len(tracks), PPQ) + b"".join(tracks))


# ----------------------------------------------------------------------------
# Commands
# ----------------------------------------------------------------------------

def bar_label(score, bi):
    return score["bars"][bi].get("num", bi + 1)


def report(score, flags, out=sys.stdout):
    errs = [f for f in flags if f[0] == "E"]
    warns = [f for f in flags if f[0] == "W"]
    for sev, bi, v, msg in flags:
        where = ("bar %d" % bar_label(score, bi)) if bi is not None else "-"
        out.write("  %s %-8s %-4s %s\n" % ("ERROR  " if sev == "E" else "warning", where, v or "", msg))
    out.write("%d bars, %d voices (%s): %d errors, %d warnings\n" % (
        len(score["bars"]), len(score["voices"]), " ".join(score["voices"]), len(errs), len(warns)))
    return len(errs)


def finish(score, notes_path, midi_path, opts):
    flags = list(score.get("flags", []))
    check(score, flags)
    mflags = []
    write_midi(score, midi_path, mflags, program=opts.program)
    flags += mflags
    flags.sort(key=lambda f: (f[1] is None, f[1] or 0))
    if notes_path and opts.cmd == "convert":
        write_notes(score, flags, notes_path)
    elif notes_path:
        refresh_flags(notes_path, flags)
    nerr = report(score, flags)
    print("wrote %s%s" % (midi_path, (" and %s" % notes_path) if notes_path else ""))
    if nerr:
        print("The MIDI file still has known errors: correct the .notes file and run `pdf2midi midi` on it.")
    return nerr


def parse_pages(spec, npages):
    if not spec:
        return 1, npages
    mo = re.match(r"^(\d+)(?:-(\d+))?$", spec)
    if not mo:
        raise SystemExit("--pages wants N or N-M")
    a = int(mo.group(1))
    return a, int(mo.group(2) or a)


def pdf_pages(pdf):
    try:
        out = subprocess.run(["pdfinfo", pdf], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout.decode()
        return int(re.search(r"Pages:\s+(\d+)", out).group(1))
    except Exception:
        raise SystemExit("cannot read %s (is poppler installed?)" % pdf)


def cmd_convert(opts):
    pdf = opts.pdf
    first, last = parse_pages(opts.pages, pdf_pages(pdf))
    name = opts.name or os.path.splitext(os.path.basename(pdf))[0]
    outdir = opts.outdir or os.path.dirname(os.path.abspath(pdf))
    notes_path = os.path.join(outdir, name + ".notes")
    midi_path = os.path.join(outdir, name + ".mid")
    if os.path.exists(notes_path) and not opts.force:
        raise SystemExit("%s exists (it may hold your corrections).\nUse `pdf2midi midi` on it, "
                         "or --force to recognise the PDF again and overwrite it." % notes_path)
    work = opts.work or os.path.join(outdir, ".pdf2midi", name)
    if opts.force and os.path.isdir(work):
        shutil.rmtree(work)
    os.makedirs(work, exist_ok=True)

    dpi = opts.dpi
    if not dpi:  # choose a resolution that gives Audiveris ~20 pixels per staff space
        pages = render_pages(pdf, first, first, 150, work)
        w, h, pix = read_pgm(pages[first])
        st = find_staves(w, h, pix)
        if not st:
            raise SystemExit("no staves found on page %d" % first)
        il = sorted(s.il for s in st)[len(st) // 2]
        dpi = int(min(600, max(200, round(150 * 20.0 / il / 10) * 10)))
    print("rendering pages %d-%d at %d dpi" % (first, last, dpi))
    pages = render_pages(pdf, first, last, dpi, work)

    images = []
    log = []
    for pno in sorted(pages):
        w, h, pix = read_pgm(pages[pno])
        systems = find_systems(w, h, pix, opts.staves_per_system)
        for k, sysk in enumerate(systems):
            src = "p%ds%d" % (pno, k + 1)
            a, b = 0, len(sysk) - opts.skip_bottom
            if opts.only_bottom:
                a, b = len(sysk) - opts.only_bottom, len(sysk)
            keep = b - a
            if keep < 1 or a < 0:
                log.append(("W", None, None, "%s: only %d staves, nothing left to read; ignored"
                            % (src, len(sysk))))
                continue
            y0, y1 = crop_bounds(systems, k, a, b, h)
            img = os.path.join(work, src + ".png")
            if not os.path.exists(img):
                write_png(img, w, y1 - y0, pix[y0 * w:y1 * w])
            images.append((src, img, keep))
        os.remove(pages[pno])
    print("%d systems found; running Audiveris (this takes a while)" % len(images))
    run_audiveris([im for _, im, _ in images], work, opts.jobs)

    files = []
    for src, img, keep in images:
        got = sorted(glob.glob(os.path.join(work, src + "*.mxl")))
        files.append((src, got[0] if got else None))
        if len(got) > 1:
            log.append(("W", None, None, "%s: Audiveris split this system into %d movements, using the first"
                        % (src, len(got))))
    score = stitch(files, opts.voice_list, opts, log)
    score["flags"] = log
    if not score["title"]:
        score["title"] = name
    return 1 if finish(score, notes_path, midi_path, opts) else 0


def cmd_midi(opts):
    src = opts.file
    base = os.path.splitext(src)[0]
    midi_path = opts.output or base + ".mid"
    if src.endswith(".notes"):
        score = read_notes(src)
        return 1 if finish(score, src if not opts.output else None, midi_path, opts) else 0
    log = []
    opts.system_map = {}
    score = stitch([("xml", src)], opts.voice_list, opts, log)
    score["flags"] = log
    score["title"] = score["title"] or os.path.basename(base)
    return 1 if finish(score, None, midi_path, opts) else 0


def cmd_check(opts):
    score = read_notes(opts.file)
    flags = check(score, [])
    for v in score["voices"]:
        voice_notes(score, v, flags)
    flags.sort(key=lambda f: (f[1] is None, f[1] or 0))
    return 1 if report(score, flags) else 0


def pitch_bags(score):
    """{src: [Counter of sounding pitches per bar]}, tie continuations left out."""
    starts = []
    t = F(0)
    for bar in score["bars"]:
        starts.append(t)
        t += bar["len"]
    bags = [collections.Counter() for _ in score["bars"]]
    for v in score["voices"]:
        for s, e, m in voice_notes(score, v, []):
            bi = max(i for i, st in enumerate(starts) if st <= s)
            bags[bi][m] += 1
    out = collections.OrderedDict()
    for bar, bag in zip(score["bars"], bags):
        out.setdefault(bar["src"], []).append(bag)
    return out


def cmd_compare(opts):
    """Compare which pitches occur where in two .notes files of the same music."""
    a, b = read_notes(opts.file), read_notes(opts.other)
    check(a, [])
    check(b, [])
    first = {}
    for i, bar in enumerate(a["bars"]):
        first.setdefault(bar["src"], bar_label(a, i))
    A, B = pitch_bags(a), pitch_bags(b)
    key = (lambda m: m) if opts.exact else (lambda m: m % 12)
    name = pitch_name if opts.exact else (lambda m: pitch_name(m).rstrip("-0123456789"))
    ndiff = 0

    def show(where, only_a, only_b):
        print("%-12s only in first: %-20s only in second: %s" % (
            where, " ".join(name(m) for m in sorted(only_a)) or "-",
            " ".join(name(m) for m in sorted(only_b)) or "-"))

    for src in A:
        if src not in B:
            print("%s: not in %s" % (src, opts.other))
            continue
        xs = [set(key(m) for m in bag) for bag in A[src]]
        ys = [set(key(m) for m in bag) for bag in B[src]]
        if len(xs) == len(ys):
            # a pitch counts as missing only if the neighbouring bars lack it too
            def near(sets, i):
                return set().union(*sets[max(0, i - 1):i + 2])
            for i in range(len(xs)):
                only_a, only_b = xs[i] - near(ys, i), ys[i] - near(xs, i)
                if only_a or only_b:
                    ndiff += 1
                    show("bar %d" % (first[src] + i), only_a, only_b)
        else:
            x, y = set().union(*xs), set().union(*ys)
            if x != y:
                ndiff += 1
                show("bars %d-%d" % (first[src], first[src] + len(xs) - 1), x - y, y - x)
    print("%d places differ%s" % (ndiff, "" if opts.exact else " (octaves ignored; --exact compares them too)"))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="pdf2midi", description=__doc__.split("\n\n")[0])
    ap.add_argument("--version", action="version", version=VERSION)
    sub = ap.add_subparsers(dest="cmd")

    c = sub.add_parser("convert", help="recognise a PDF: writes NAME.notes and NAME.mid")
    c.add_argument("pdf")
    c.add_argument("--pages", help="page range of one piece, e.g. 5-12 (default: all)")
    c.add_argument("--name", help="base name of the output files (default: name of the PDF)")
    c.add_argument("--title", help="title stored in the files")
    c.add_argument("-o", "--outdir", help="where to write (default: next to the PDF)")
    c.add_argument("--voices", default="", help="names of the staves, top to bottom, e.g. S,A,T,B or S1,S2,A,T,B")
    c.add_argument("--skip-bottom", type=int, default=0, metavar="N",
                   help="ignore the lowest N staves of every system (2 drops a piano part)")
    c.add_argument("--only-bottom", type=int, default=0, metavar="N",
                   help="read only the lowest N staves of every system (2 reads just the piano part)")
    c.add_argument("--system", action="append", default=[], metavar="pNsM=A,B,..",
                   help="staff names for one system that differs, e.g. p19s1=Solo,S,A,T,B ('-' skips a staff)")
    c.add_argument("--staves-per-system", type=int, default=0, metavar="N",
                   help="force N staves per system if the systems are not detected correctly")
    c.add_argument("--tempo", type=float, help="quarter notes per minute")
    c.add_argument("--dpi", type=int, default=0, help="rendering resolution (default: automatic)")
    c.add_argument("--jobs", type=int, default=4, help="parallel Audiveris processes")
    c.add_argument("--work", help="directory for intermediate files (default: OUTDIR/.pdf2midi/NAME)")
    c.add_argument("--force", action="store_true", help="recognise again, overwriting NAME.notes")

    m = sub.add_parser("midi", help="make MIDI from a corrected .notes file (or from MusicXML)")
    m.add_argument("file")
    m.add_argument("-o", "--output", help="MIDI file to write")
    m.add_argument("--voices", default="")
    m.add_argument("--tempo", type=float)
    m.add_argument("--title")

    k = sub.add_parser("check", help="check a .notes file and list what looks wrong")
    k.add_argument("file")

    q = sub.add_parser("compare", help="list bars where two .notes files of the same music use different "
                       "pitches (e.g. the voices against a piano reduction read with --only-bottom 2)")
    q.add_argument("file")
    q.add_argument("other")
    q.add_argument("--exact", action="store_true", help="also report notes that differ only in octave")

    for p in (c, m):
        p.add_argument("--program", type=int, default=0, help="MIDI instrument number, 0-127 (default 0, piano)")
        p.add_argument("--no-tenor-fix", dest="tenor_fix", action="store_false",
                       help="do not lower T voices an octave when their treble clef was read without its 8")

    opts = ap.parse_args(argv)
    if not opts.cmd:
        ap.print_help()
        return 2
    if opts.cmd in ("convert", "midi"):
        opts.voice_list = [v for v in opts.voices.split(",") if v]
    if opts.cmd == "convert":
        opts.system_map = {}
        for s in opts.system:
            if "=" not in s:
                raise SystemExit("--system wants pNsM=NAME,NAME,...")
            a, b = s.split("=", 1)
            opts.system_map[a] = b.split(",")
        return cmd_convert(opts)
    if opts.cmd == "midi":
        return cmd_midi(opts)
    if opts.cmd == "compare":
        return cmd_compare(opts)
    return cmd_check(opts)


if __name__ == "__main__":
    sys.exit(main())
