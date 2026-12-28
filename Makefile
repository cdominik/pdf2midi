# pdf2midi: PDF sheet music -> rehearsal MIDI
#
#   make install     install poppler, Audiveris and its OCR data, put a
#                    `pdf2midi` command in $(BINDIR), and install the
#                    Claude Code skill that does the proofreading
#   make check       show whether everything needed is in place
#   make test        run the unit tests (need none of the external programs)
#   make uninstall   remove the command and the skill (leaves Audiveris alone)

BINDIR            ?= $(HOME)/bin
AUDIVERIS_VERSION ?= 5.11.0
PYTHON            ?= python3
SKILLDIR          ?= $(HOME)/.claude/skills

.PHONY: install deps link skill check test uninstall

install: deps link skill check

deps:
	sh install-deps.sh $(AUDIVERIS_VERSION)

link:
	mkdir -p $(BINDIR)
	ln -sf $(CURDIR)/pdf2midi.py $(BINDIR)/pdf2midi
	chmod +x pdf2midi.py
	@echo "==> linked $(BINDIR)/pdf2midi"
	@case ":$$PATH:" in *":$(BINDIR):"*) ;; *) echo "    note: $(BINDIR) is not on your PATH";; esac

skill:
	mkdir -p $(SKILLDIR)
	ln -sfn $(CURDIR)/skill/pdf2midi $(SKILLDIR)/pdf2midi
	@echo "==> Claude Code skill linked: $(SKILLDIR)/pdf2midi"

check:
	@$(PYTHON) -c 'import sys; assert sys.version_info >= (3, 8), "Python 3.8 or newer is needed"' && echo "ok  python3"
	@command -v pdftoppm >/dev/null && echo "ok  pdftoppm" || { echo "MISSING pdftoppm (poppler)"; exit 1; }
	@$(PYTHON) -c 'import pdf2midi; print("ok  Audiveris:", pdf2midi.find_audiveris())'

test:
	$(PYTHON) -m unittest discover -s tests -v

uninstall:
	rm -f $(BINDIR)/pdf2midi $(SKILLDIR)/pdf2midi
