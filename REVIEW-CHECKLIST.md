# Review readiness checklist

Rob's requirement (2026-12-19): quality that passes all reviews.
Nobody can guarantee a sponsor or FTP-master decision; this is the
checklist of what each reviewer actually looks at, and where we
stand.  Items are only marked done when verified.

## Code review (sponsor reads the source)

- [x] No privileges, no vendor tools, no network, no shell-outs.
- [x] Sleeping card is never woken by sensor reads (tested).
- [x] fdinfo VRAM labelled partial (same-uid only), load is global.
- [x] Config file treated as untrusted: type-checked, clamped,
      deduplicated, capped; atomic save; save failure cannot crash
      the applet.  Pure module (`gpu_meter_config.py`) so this is
      unit-tested without GTK.
- [x] CLI arguments validated; clean Ctrl-C / broken-pipe exits.
- [x] Sampling on a worker thread, lock against card rediscovery;
      sample failure degrades, never takes the panel down.
- [x] Tooltip markup escapes every interpolated field.
- [x] Accessibility name/description on the meter; focusable.
- [x] gettext infrastructure on all user-visible strings; About
      dialog with version, copyright and license.
- [x] 15 unit tests: discovery, AMD, Intel deltas, PL1/PL2,
      suspended card, hostile config, CLI validation, custom
      panel names, hide-unreported metrics, other setups
      (nouveau/no hwmon, Intel iGPU, four cards, no cards).
      Fixtures mirror COLUMBIA's real hwmon layout (Arc xe
      channel-2 package power only, 190 W PL1; WX power1_input,
      170 W cap) after Rob's --debug output exposed the
      channel-1 assumption.
- [ ] Gemma independent review (Rob's standing rule) - pending,
      must not interrupt the WX 9100 workload.
- [x] Live on COLUMBIA 2026-12-19: system install on the panel,
      Arc + WX load/VRAM/watts-over-cap sane under real load
      (incl. a real 175/170 W transient overshoot, not clamped),
      Rob approved ("much better I like it", "seems perfect").
      Sampler also verified live on Odyssey (Lexa PRO 5/25 W,
      UHD 620 load only, unreported parts hidden).
- [ ] Still to confirm live: preferences reorder/custom name
      (Edit name... button shipped 2026-12-19 evening, awaiting
      Rob's reinstall), Add to Panel thumbnail after icon-cache
      refresh fix, panel resize/orientation scaling, add/remove,
      long-run CPU cost, sleeping-card wake/sleep transitions on
      the hybrid laptop.

## Debian packaging review (sponsor + lintian)

- [x] debhelper-compat 14, Standards-Version 4.7.4 (current
      Policy), dh-sequence-python3, Rules-Requires-Root: no,
      Multi-Arch: foreign, Architecture: all.
- [x] Man page for the CLI; autopkgtest smoke test declared;
      unit tests run at build time.
- [x] Applet/D-Bus definitions generated from shared templates;
      icon in hicolor scalable; applet in /usr/libexec with the
      executable bit restored after dh_fixperms.
- [x] Panel mock excluded from release tarballs (export-ignore)
      so it can never be mistaken for a screenshot.
- [x] Real dpkg-buildpackage build (2026-12-19, debhelper 13
      on the VM with -d for the compat-14 build-dep; sbuild
      clean-chroot on Debian still to do before upload).
      (Staging layout was
      simulated and import-tested only.  Do not claim more.)
- [x] lintian run 2026-12-19: only initial-upload-closes-no-bugs
      (expected until ITP is filed) and newer-standards-version
      (VM lintian is older than Policy 4.7.4).  All other tags
      fixed: python3 build-dep, watch format, Testsuite field,
      upstream metadata, nocheck handling, debian/ export-ignore.
- [x] Maintainer email, Homepage, Vcs-* filled for
      github.com/Rob-Rogers/mate-gpu-meter (Rob to confirm).
- [x] debian/watch + debian/upstream/metadata added.
- [ ] Reproducible build check (diffoscope on two builds).

## NEW queue / DFSG review (FTP masters, file by file)

- [x] License chosen by Rob: LGPL-2.1-or-later.  Full text in
      LICENSE, SPDX header in every source file, DEP-5
      debian/copyright.
- [x] No vendored code, no binary blobs, no generated files in
      the source tree; icon is hand-written SVG.
- [x] All dependencies already in main -> main, not contrib.
- [ ] Upstream tarball from a tagged release, matching the
      Debian source package exactly.

## Submission (only after the above, Rob approves exact text)

- [x] ITP filed by Rob 2026-12-19 21:15 EST, acknowledged as
      Bug#1158398 (verified live on bugs.debian.org); changelog
      now carries Closes: #1158398, clearing the last lintian
      warning. Changelog/docs push to GitHub pending Rob's go.
- [ ] mentors.debian.net upload, RFS bug (draft: RFS-DRAFT.txt,
      Rob approves exact text; changelog UNRELEASED -> unstable
      and sbuild/autopkgtest before upload).
- [ ] Approach the Debian MATE team for sponsorship.
- [ ] Respond to sponsor review rounds; NEW queue; unstable;
      testing migration.
