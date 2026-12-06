# operator - the Osmocom network: its configuration, its launcher, its installation.
#   make install [BINDIR=/usr/local/bin]   links osmocom, operator and op_norf into BINDIR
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
	ln -sfn $(CURDIR)/osmocom  $(DESTDIR)$(BINDIR)/osmocom

osmo:
	$(CURDIR)/install.sh

configs:
	$(CURDIR)/install.sh --configs

check:
	$(CURDIR)/install.sh --check

uninstall:
	rm -f $(DESTDIR)$(BINDIR)/operator $(DESTDIR)$(BINDIR)/op_norf $(DESTDIR)$(BINDIR)/osmocom

.PHONY: all install osmo configs check uninstall

# make deb: the package osmo-banc-operator into dist/ (Ubuntu 24.04; needs dpkg-dev and debhelper).
# Built in a copy: nothing is left beside the repository. -d: nothing is compiled, no build-essential needed.
.PHONY: deb
deb:
	@command -v dpkg-buildpackage >/dev/null || { echo "sudo apt install dpkg-dev debhelper"; exit 1; }
	@D="$$(mktemp -d)" && mkdir "$$D/src" \
	  && tar --exclude=./dist --exclude=./.git -cf - . | tar -C "$$D/src" -xf - \
	  && (cd "$$D/src" && dpkg-buildpackage -us -uc -b -d >"$$D/build.log" 2>&1 || { tail -20 "$$D/build.log"; exit 1; }) \
	  && mkdir -p dist && cp "$$D"/osmo-banc-operator_*.deb dist/ && rm -r "$$D"
	@ls -1 dist/osmo-banc-operator_*.deb
