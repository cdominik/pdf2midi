---
name: pdf2midi
description: Turn a PDF of choral sheet music into rehearsal MIDI files, one track per voice, using the pdf2midi tool and then proofreading its draft against the score. Use when asked to make MIDI (or rehearsal/practice files) from a sheet music PDF, or to correct or regenerate a .notes file.
---

# PDF sheet music to rehearsal MIDI

The `pdf2midi` command does the mechanical part: it cuts the pages into
systems, runs Audiveris (optical music recognition) and writes a draft
`NAME.notes` text file plus `NAME.mid`. **The draft is never good enough
as it is.** Your job is the part the tool cannot do: correct the draft
against the printed score until it matches note for note, then make the
MIDI. Accuracy matters more than speed; a choir will learn from these
files.

If `pdf2midi` is not on the PATH, run `make install` in the pdf2midi
repository (https://github.com/cdominik/pdf2midi). `pdf2midi --help` and
the repository's README describe every option and the `.notes` format;
the header of each `.notes` file repeats the format.

## 1. Look at the PDF first

- `pdfinfo` and `pdffonts`/`pdfimages -list`: is it engraved (made by
  notation software: vector, few or no images) or a scan (one image per
  page)? Scans are recognised badly; say so before spending time, and
  expect to enter most bars by hand.
- Render small previews (`pdftoppm -r 40 -png`, tile them with `montage`)
  and look at them. Find out:
  - how many pieces the PDF holds and on which pages each starts and ends;
  - the staves of a system from top to bottom (S, A, T, B? two soprano
    staves? a piano part?), and whether any system has a different number
    of staves (a solo staff, a part splitting onto two staves);
  - whether the piano part is wanted. A reduction marked "for rehearsal
    only" is not; ask if it is unclear.
- Copy-protected PDFs (print allowed) work: the tool only renders pages.

## 2. Make the drafts

Work in a scratch directory, not in the folder that holds the PDF. One
`convert` per piece:

    pdf2midi convert score.pdf --pages 5-12 --name may --title "II - Love, whose month is ever May" \
        -o WORK --skip-bottom 2 --voices S,A,T,B

- `--skip-bottom 2` drops a piano part. Always drop staves that are not
  wanted: they make the recognition of the others worse.
- `--voices` names the staves top to bottom. `S A T B` (optionally with a
  digit, `S1`) become the track names Soprano, Alto, Tenor, Bass; any
  other name is used as it is.
- If the tool reports a system with a different number of staves, look at
  that system and name its staves: `--system p11s1=S,S2,A,T,B` (`-` skips
  a staff). A voice that exists on a few systems only is fine.
- If there is a piano reduction of the voices, also read it on its own; it
  is an independent second reading of the pitches for step 4:

      pdf2midi convert score.pdf --pages 5-12 --name may-piano -o PIANO --only-bottom 2 --voices P

- Render the full pages once for proofreading: `pdftoppm -r 200 -gray -png score.pdf WORK/page`.
  The voices-only system images are in `WORK/.pdf2midi/NAME/pNsM.png`.

## 3. Proofread every bar

The checker (`pdf2midi check FILE.notes`) only knows whether bars add up.
A bar that adds up can still be wrong, so every bar is compared with the
print, not just the flagged ones. With several pieces, give each piece to
its own subagent in parallel (one agent per `.notes` file, never two on
one file) and pass on the whole of this section; otherwise do it yourself.

What the recogniser typically gets wrong:
- A time signature in mid-line: its digits are read as a chord of two half
  notes, the barline before it is lost, and several bars are merged into
  one. Rewrite such systems completely.
- Ties, above all across system and page breaks, are dropped.
- Accidentals, triplets, dotted rhythms, whole-bar rests, divisi.

How to work:
1. Cut each system image into overlapping pieces that are actually
   readable (`magick pNsM.png -crop 1100x+0+0 +repage a.png`, then offsets
   950, 1900, ...) and look at them. Zoom further (one staff, `-resize 200%`)
   whenever the line or space of a notehead, or an accidental, is not
   completely clear. Never guess.
2. Make the bars under each `# ---- pNsM` line match the print. Keep those
   comment lines. Make each `bar N` equal the printed bar number: the
   number printed at the start of every system must be the number of that
   system's first bar. This catches missing and extra bars. An upbeat is
   `bar 0`.
3. Time signature (`3/4`), key signature (`key=2`, flats negative) and
   tempo (`tempo=60`) go on the `bar` line where they change; the first
   bar carries the key. Music without time signatures: no signature, but
   `len=N` (quarter notes) on every bar, found by counting note values.
4. Pitches are sounding pitches with octave (`c4` is middle C). Apply the
   key signature and earlier accidentals in the bar (an accidental holds
   to the end of the bar in its octave; a tie carries it over the
   barline). A tenor staff with a treble clef and a small 8 sounds an
   octave below a normal treble clef: write what sounds (roughly c3 to g4).
5. A tie is `~` after the first note, also across barlines and breaks. An
   arc between notes of different pitch is a slur: ignore it.
6. `r/4` rest, `R` whole-bar rest alone on the line, `8t` triplet, `4.`
   dotted, `=3/4` any other length in quarter notes (use it for duplets,
   quadruplets and the like). Two notes at once on a staff are a chord
   `g3+b3/4`; two lines with different rhythms are two layers separated by
   `&`. A solo passage stays in the voice of its staff.
7. The `tempo:` header is the first metronome mark in quarter notes per
   minute (dotted quarter = 60 is 90). Ignore dynamics, lyrics, rall.,
   fermatas; say in the report where tempo changes were left out.
8. Run the checker often. Finish only with 0 errors and every warning
   looked at (range and leap warnings can be legitimate).
9. Then read every system once more against the image, voice by voice:
   count the notes in each bar, check each accidental, check each tie.

A proofreader's report must list every spot it is less than sure of (bar,
voice, the doubt). An honest "unsure" is worth more than a confident guess.

## 4. Verify independently

Do not take the proofreading on trust, your own or a subagent's.

- `pdf2midi compare may.notes PIANO/may-piano.notes` lists bars where the
  voices have a pitch the piano reading lacks, or the reverse. The piano
  reading is an uncorrected draft, so most entries are its mistakes (a
  note held by a tie is the usual false alarm), but look at every listed
  bar in the full-page image and settle it by eye.
- Read a sample of bars yourself against the full-page images, including
  the hardest passages (metre changes, chromatic bars, divisi) and every
  spot a proofreader was unsure of.
- If a sample turns up errors, that piece needs another complete pass.

## 5. Deliver

    pdf2midi midi may.notes

writes `may.mid`. Unless told otherwise, put the MIDI next to the PDF,
named `Composer - Title.mid`, and put the corrected `.notes` file beside
it so a wrong note can be fixed later and the MIDI regenerated. Never
commit scores, `.notes` or MIDI files of music to the pdf2midi repository.

Report plainly: what was checked and how, what was not (you cannot listen
to the result), which readings are judgement calls, and that tempo changes
and fermatas are not played. Recommend a listen-through against the score.
