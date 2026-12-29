# Python production environment check

At the same ten [pinned revisions](python-environment-dev.csv), five repositories
previously got past setup. All ten now install and pass the environment gate.
These are development repositories. This does not measure repair success.

Production clones full history and tags and initializes HTTPS submodules.
The planner reads CI, Makefile test targets, tox, nox and packaging metadata
as data. It records the source of selected commands and dependencies in
environment.json. It translates a subset of declarations into pytest or
unittest commands rather than executing workflow scripts on the host.

Each project was installed editable into a disposable Python 3.12 container
with network access and without host credentials. Verification reused the
prepared image for two fresh network-disabled containers. Both runs had to
import the project from the current workspace and match on exit code and
named outcomes. The 5,862 identities per pass comprise 5,782 passes and 80
skips. All ten exit-code pairs were zero. No model calls, test edits or PRs.

## Development failures and recovery

- DiskCache needed tox dependencies and settings. Importing before coverage
  in the same interpreter gave 83% and failed the 98% threshold. Separate
  import checks and configured test workers preserved the coverage gate.
- TOMLKit needed its pinned fixture submodule. GPXPy needed the unittest
  target behind make test. ISODate needed generated SCM version metadata.
- JSONPickle needed testing extras. The first download exceeded 420 seconds.
  The setup deadline is now 1,200 seconds. Two runs then showed 36 Ruff
  EXE002 failures from Windows file modes. Restoring Git executable bits
  in the test copy cleared them without disabling Ruff.
- SimpleJSON's native editable build failed. Its CI-declared pure Python
  build succeeded with 48 skips. Native extensions were not verified.
  Colorama, Six and JSONPickle reported 14, 15 and 3 skips respectively.
- Four local harness tests initially failed with missing Git config values.
  With clean Git settings, 272 tests and two subtests passed, including
  the Docker fake-provider integration test.

The check compares two runs from one prepared image, not two independent
dependency resolutions. Package versions can change on fresh installs.
It does not cover arbitrary CI syntax, other Python versions or other languages.
