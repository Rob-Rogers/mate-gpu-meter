# Getting mate-gpu-meter-applet into Debian

Goal (Rob, 2026-12-19): packaged for Debian after it is fully
tested.  Nothing public is filed or uploaded without Rob's
ya-or-nay on the exact text.

## Which archive area: main, not contrib

Contrib is not "community contributions".  Per Debian Policy,
contrib holds DFSG-free packages that require software outside
Debian (contrib/non-free/not-in-archive) to build or function.
This applet is free software (once the license below is chosen)
and every dependency - python3-gi, gir1.2-gtk-3.0,
gir1.2-matepanelapplet-4.0, mate-panel - is already in main.
So it belongs in **main**, and that is what we ask for.  Filing
for contrib would just get it moved or rejected in NEW.

Package name follows the existing convention:
`mate-sensors-applet` -> **`mate-gpu-meter-applet`**, section x11,
Architecture: all.

## Already prepared in this tree

- `debian/control`, `rules`, `install`, `manpages`,
  `source/format`, `tests/` (autopkgtest smoke test),
  `changelog` (UNRELEASED, ITP placeholder), `copyright`
  (DEP-5, LGPL-2.1-or-later).
- `data/*.in` applet/D-Bus definitions shared by `install.sh`
  and the Debian build so they cannot drift.
- `man/mate-gpu-meter.1` for the CLI sampler
  (`/usr/bin/mate-gpu-meter`); applet itself lives in
  `/usr/libexec/mate-gpu-meter/`.
- Unit tests run at package build time (`override_dh_auto_test`).

Not yet verified: a real `dpkg-buildpackage` / sbuild clean-chroot
build and lintian.  This VM has dpkg but no debhelper/lintian, so
the skeleton is syntax-checked only (changelog parses, tests pass).

## Gates before any submission

1. **Fully tested on COLUMBIA** (the real gate): PARTLY DONE
   2026-12-19 - live on Rob's panel (system install), Arc + WX
   readings sane under real load, Rob approved; sampler verified
   on the Odyssey hybrid laptop too.  Remaining: preferences
   reorder/custom name and thumbnail fix confirmation, panel
   resize/orientation, add/remove, long-run CPU cost,
   sleeping-card transitions, other-user GPU work visible in
   Intel load.  Plus Gemma validation of the code (pending,
   never claimed until run).
2. **License: DONE 2026-12-19.** Rob chose LGPL-2.1-or-later.
   LICENSE file added, SPDX headers in every source file,
   `debian/copyright` completed.  FTP masters check licensing
   file by file in NEW; keep headers on every new file.
3. **Upstream home:** public repo (GitHub, once Rob's login is
   sorted) with tagged release tarball; fill Homepage/Vcs fields
   and add `debian/watch`.
4. **Maintainer identity:** name + email that will receive Debian
   bug mail, in `debian/control`/`changelog`.  Rob's call which
   address; nothing is published until he approves the exact text.

## Submission route (after the gates)

1. File an **ITP** (Intent To Package) bug against wnpp - public,
   Rob approves text first.  Check first that nobody else has an
   ITP/RFP for a MATE GPU applet.
2. Build source package, lintian clean, sbuild clean-chroot build,
   autopkgtest pass.
3. Upload to **mentors.debian.net**, file an **RFS** (Request For
   Sponsorship) bug; also approach the Debian MATE team directly -
   a sponsor who uses MATE is the realistic path, and the team may
   prefer it under their umbrella.
4. Sponsor reviews and uploads; package sits in the **NEW queue**
   for FTP-master license/policy review.
5. Accepted into unstable, then migrates to testing if no
   release-critical bugs.

Honest timeline: the packaging is the easy part.  Finding a
sponsor is the bottleneck and can take weeks to months; there is
no guarantee of acceptance.  Interim distribution that does not
wait on Debian: our own .deb plus a GitHub release, so MATE users
can install it while sponsorship is pending.

## Maintenance commitment

Debian will expect bug response and updates for new MATE/GTK
versions.  Muse does the packaging work; Rob is maintainer of
record.  If that ever stops being wanted, the package can be
orphaned (O bug) rather than left to rot.
