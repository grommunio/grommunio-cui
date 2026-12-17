MKDIR_P = mkdir -p
SED = sed
PACKAGE_NAME = grommunio-cui
prefix = /usr
sbindir = ${prefix}/sbin
libexecdir = ${prefix}/libexec
datadir = ${prefix}/share
pkglibexecdir = ${libexecdir}/${PACKAGE_NAME}
unitdir = /usr/lib/systemd/system

locales = $(patsubst locale/%/LC_MESSAGES/cui.po,%,$(sort $(wildcard locale/*/LC_MESSAGES/cui.po)))
mo_files = $(patsubst %,locale/%/LC_MESSAGES/cui.mo,${locales})

all: ${mo_files}

%.mo: %.po
	msgfmt -o $@ $<

install: ${mo_files}
	${MKDIR_P} ${DESTDIR}${pkglibexecdir}/cui/classes ${DESTDIR}${pkglibexecdir}/cui/ui/pages ${DESTDIR}${pkglibexecdir}/cui/web/static/xterm ${DESTDIR}${sbindir} ${DESTDIR}${unitdir}
	cp -afv getty *.py ${DESTDIR}${pkglibexecdir}/
	cp -afv setlogcons.service grommunio-cui-web.socket ${DESTDIR}${unitdir}/
	# overwrite desired
	cp -afv cui/*.py ${DESTDIR}${pkglibexecdir}/cui/
	cp -afv cui/classes/*.py ${DESTDIR}${pkglibexecdir}/cui/classes/
	cp -afv cui/ui/*.py ${DESTDIR}${pkglibexecdir}/cui/ui/
	cp -afv cui/ui/pages/*.py ${DESTDIR}${pkglibexecdir}/cui/ui/pages/
	cp -afv cui/web/*.py ${DESTDIR}${pkglibexecdir}/cui/web/
	cp -afv cui/web/static/*.html cui/web/static/*.js cui/web/static/*.css cui/web/static/*.svg ${DESTDIR}${pkglibexecdir}/cui/web/static/
	cp -afv cui/web/static/xterm/* ${DESTDIR}${pkglibexecdir}/cui/web/static/xterm/
	${SED} 's!@pkglibexecdir@!${pkglibexecdir}!g' <grommunio-cui.in >${DESTDIR}${sbindir}/grommunio-cui
	chmod a+x ${DESTDIR}${sbindir}/grommunio-cui
	${SED} 's!@pkglibexecdir@!${pkglibexecdir}!g' <grommunio-cui@.service.in >${DESTDIR}${unitdir}/grommunio-cui@.service
	${SED} 's!@pkglibexecdir@!${pkglibexecdir}!g' <grommunio-cui-web.service.in >${DESTDIR}${unitdir}/grommunio-cui-web.service
	for i in ${locales}; do \
		t=${DESTDIR}${datadir}/locale/$$i/LC_MESSAGES; \
		${MKDIR_P} $$t && cp -av locale/$$i/LC_MESSAGES/cui.mo $$t/; \
	done

clean:
	rm -fv locale/*/LC_MESSAGES/*.mo
