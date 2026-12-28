# pdf2midi: PDF sheet music -> rehearsal MIDI
#
#   make install     install poppler, Audiveris and its OCR data, and put
#                    a `pdf2midi` command in $(BINDIR)
#   make check       show whether everything needed is in place
#   make test        run the unit tests (need none of the external programs)
#   make uninstall   remove the `pdf2midi` command (leaves Audiveris alone)

BINDIR            ?= $(HOME)/bin
AUDIVERIS_VERSION ?= 5.11.0
PYTHON            ?= python3

.PHONY: install deps link check test uninstall

install: deps link check

deps:
	sh install-deps.sh $(AUDIVERIS_VERSION)

link:
	mkdir -p $(BINDIR)
	ln -sf $(CURDIR)/pdf2midi.py $(BINDIR)/pdf2midi
	chmod +x pdf2midi.py
	@echo "==> linked $(BINDIR)/pdf2midi"
	@case ":$$PATH:" in *":$(BINDIR):"*) ;; *) echo "    note: $(BINDIR) is not on your PATH";; esac

check:
	@$(PYTHON) -c 'import sys; assert sys.version_info >= (3, 8), "Python 3.8 or newer is needed"' && echo "ok  python3"
	@command -v pdftoppm >/dev/null && echo "ok  pdftoppm" || { echo "MISSING pdftoppm (poppler)"; exit 1; }
	@$(PYTHON) -c 'import pdf2midi; print("ok  Audiveris:", pdf2midi.find_audiveris())'

test:
	$(PYTHON) -m unittest discover -s tests -v

uninstall:
	rm -f $(BINDIR)/pdf2midi
