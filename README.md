# pdf2midi

Turn a PDF of choral sheet music into MIDI files for rehearsal, one track
per voice.

The recognition itself is done by [Audiveris](https://github.com/Audiveris/audiveris),
an open-source optical music recognition program. `pdf2midi` wraps it in a
pipeline that is built around one fact: **no music recogniser is reliable
enough to trust blindly.** So instead of going straight from PDF to MIDI,
it stops at a small text file that you can proofread against the score,
checks that file for everything a program can check, and makes the MIDI
from the corrected text.

    PDF ──▶ page images ──▶ one image per system, ──▶ Audiveris ──▶ NAME.notes ──▶ NAME.mid
                            unwanted staves removed                 (you proofread)

What it does to help recognition and correction:

- Each system is recognised on its own, so you say once which staff is
  which voice and a passage can never land in the wrong part.
- Staves you do not want (a piano reduction) are cut away before
  recognition. This alone removes many rhythm errors.
- The resolution is chosen automatically to suit Audiveris.
- If one staff's key signature is misread, the other staves outvote it.
- A tenor clef read without its little 8 is put in the right octave.
- Every bar of every voice must add up to the time signature; holes, lost
  bars, dangling ties, notes outside a voice's range and leaps of more
  than an octave are listed.
- The voices can be compared against the piano reduction, which is an
  independent second reading of the same pitches.

## How good is it?

It works on PDFs made by notation software (MuseScore, Sibelius, Finale,
LilyPond, publishers' PDFs). Scans and photographs are recognised much
worse and are usually not worth it.

On simple, cleanly set music most bars come out right. On difficult music
(chromatic harmony, time signatures changing in mid-line, divisi, triplets)
expect to rewrite many bars by hand: recognition gives you a draft, the
checker tells you where it is certainly wrong, and the proofreading is
yours. A bar that adds up can still contain a wrong pitch, so always
compare the whole file with the score, and listen to the result.

Not handled: repeats and voltas are not played out (they are reported),
tempo changes, dynamics, lyrics.

## Letting Claude do the proofreading

The repository contains a [Claude Code](https://claude.com/claude-code)
skill, `skill/pdf2midi/SKILL.md`, which `make install` links into
`~/.claude/skills`. It holds the whole procedure: inspect the PDF, make
the drafts, correct every bar against the score images, cross-check
against the piano reduction, deliver the MIDI. Open Claude Code in the
folder with the PDF and ask, for example:

> Make rehearsal MIDI files from Park.pdf, one per song, choir parts only.

or type `/pdf2midi Park.pdf`. Claude reads the score images itself, which
is what makes difficult music feasible, but it is a careful reader, not an
infallible one: listen to the result against the score.

## Install

Needs macOS (tested) or Linux (untested), Python 3.8 or newer, and on
macOS [Homebrew](https://brew.sh).

    git clone https://github.com/cdominik/pdf2midi
    cd pdf2midi
    make install

This installs poppler, Audiveris (into `/Applications`; its AGPL licence
prompt is accepted for you) and the text-recognition data Audiveris needs,
links the command `pdf2midi` into `~/bin` (`make install BINDIR=/some/dir`
to put it elsewhere) and the Claude Code skill into `~/.claude/skills`. `make check` shows whether everything is in place.
`pdf2midi` itself uses only the Python standard library.

## Use

A four-part piece, the whole PDF:

    pdf2midi convert score.pdf --voices S,A,T,B

One piece out of a collection, with a piano part to ignore:

    pdf2midi convert book.pdf --pages 5-12 --name may --skip-bottom 2 --voices S,A,T,B

This writes `may.notes` and a first `may.mid` next to the PDF and lists
what the checker found. Then:

1. Open `may.notes` and the score side by side, and correct the text.
   Lines starting with `#!` show where the checker found a problem.
2. Run `pdf2midi midi may.notes` to check again and write the MIDI.
   Repeat until there are no errors left and you have read every bar.

`convert` refuses to overwrite an existing `.notes` file, so your
corrections are safe; `--force` recognises again from scratch.

### Fixing a wrong note later

Keep the `.notes` file next to the MIDI. When you find a mistake, edit
the note in the `.notes` file and run

    pdf2midi midi "Park - 3 So sweet a kiss.notes"

This checks the file again, lists anything that does not add up, and
overwrites the `.mid` of the same name beside it (`-o other.mid` writes
somewhere else). Quote the name if it contains spaces. To check without
writing a MIDI file:

    pdf2midi check "Park - 3 So sweet a kiss.notes"

Options worth knowing (see `pdf2midi convert --help` for all):

| Option | Meaning |
|---|---|
| `--voices S1,S2,A,T,B` | names of the staves from top to bottom; they become the track names (`S` → Soprano, `T` → Tenor, ...) |
| `--skip-bottom 2` | ignore the lowest two staves of every system |
| `--system p11s1=S,S2,A,T,B` | staff names for one system (page 11, system 1) that has a different number of staves; `-` skips a staff |
| `--tempo 54` | quarter notes per minute, if the metronome mark is not recognised |
| `--pages 5-12`, `--name`, `--title`, `-o DIR` | which pages, and what to call the result |

The system images that were recognised are kept in `.pdf2midi/NAME/`
(`p5s1.png` is page 5, system 1); they are handy to proofread from.

If you would rather correct in a notation program: the per-system MusicXML
files are in the same directory, and `pdf2midi midi file.musicxml --voices S,A,T,B`
makes MIDI from any MusicXML file.

### Cross-checking against a piano reduction

If the score has a piano reduction of the voices, read it separately and
compare:

    pdf2midi convert book.pdf --pages 5-12 --name may-piano --only-bottom 2 --voices P
    pdf2midi compare may.notes may-piano.notes

This lists the bars in which the voices sing a note the piano does not
play, or the other way round. Octaves are ignored and a note also counts
as present if it is in a neighbouring bar, because the piano reading is
an uncorrected draft (`--exact` is stricter). What remains is a short list
of bars to look at again: a wrong accidental in a voice shows up here
even though the bar adds up. Notes held by a tie are a common false alarm.

## The .notes format

    title: An example
    tempo: 72
    voices: S A T B

    # ---------------------------------------------------- p5s1
    bar 1  6/8  key=1
    S:   R
    A:   b3/4. b3/4 d4/8
    T:   g3~/2.
    B:   g2/4.  r/4.

    bar 2
    ...

One block per bar, one line per voice. A note is `pitch/length`.

| | |
|---|---|
| `c4` `f#4` `bb3` | pitch with octave; `c4` is middle C. Sounding pitch: key signature and accidentals are already applied, and a tenor part is written where it sounds |
| `/1 /2 /4 /8 /16 /32` | whole, half, quarter, ... |
| `/4.` `/4..` | dotted, double dotted |
| `/8t` | triplet (two thirds of the length) |
| `/=5/4` | any other length, in quarter notes |
| `r/4` | rest |
| `R` | whole-bar rest |
| `c4+e4/2` | two or more notes at once |
| `b4~/2` | tied to the next note of the same pitch |
| `... & ...` | two independent lines of music on one staff |
| `s/4`, `?` | a hole or a lost bar left by the recogniser: replace them |

On the `bar` line, write a time signature (`3/4`) or key signature
(`key=-2` for two flats) where it changes. For music without a time
signature give the bar's length in quarter notes instead: `bar 7  len=5`.
`tempo=60` on a bar line changes the tempo from that bar on. The bar
numbers are yours to choose (an upbeat can be `bar 0`, so that the
numbers agree with the print); bars are played in file order.
Text after `#` at the start of a line is a comment.

## Commands

    pdf2midi convert PDF ...     recognise; writes NAME.notes and NAME.mid
    pdf2midi midi FILE           check a .notes (or MusicXML) file and write MIDI
    pdf2midi check FILE          only check
    pdf2midi compare A B         compare the pitches in two .notes files, bar by bar

## Licence

MIT, see [LICENSE](LICENSE). Audiveris, which `make install` downloads and
`pdf2midi` runs as a separate program, has its own licence (AGPL).
