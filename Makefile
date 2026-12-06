# operator - the Osmocom network: its configuration, its launcher, its installation.
#   make install [BINDIR=/usr/local/bin]   links operator and op_norf into BINDIR
#   make osmo                              ./install.sh: the Osmocom stack from source + /etc/osmocom
#   make configs                           ./install.sh --configs
#   make check                             ./install.sh --check
#   make uninstall
PREFIX ?= /usr/local
BINDIR ?= $(PREFIX)/bin

all:
	@echo "make install (commands), make osmo (the Osmocom stack), make check"

install:
	install -d $(DESTDIR)$(BINDIR)
	ln -sfn $(CURDIR)/operator $(DESTDIR)$(BINDIR)/operator
	ln -sfn $(CURDIR)/op_norf  $(DESTDIR)$(BINDIR)/op_norf

osmo:
	$(CURDIR)/install.sh

configs:
	$(CURDIR)/install.sh --configs

check:
	$(CURDIR)/install.sh --check

uninstall:
	rm -f $(DESTDIR)$(BINDIR)/operator $(DESTDIR)$(BINDIR)/op_norf

.PHONY: all install osmo configs check uninstall
