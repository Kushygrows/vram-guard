# Contributing to VRAM Guard

Start with a reproducible example or a focused test. Keep runtime changes separate from artwork. Code contributions use the [MIT license](LICENSE); see [artwork terms](assets/NOTICE.md).

## Run the tests

Use a fresh development environment outside your live Hermes installation. With Python 3.11 or newer, from the repository root:

```sh
python -m pip install --only-binary=:all: psutil==7.2.2 PyYAML==6.0.3
python -B -W error -m unittest discover -s tests -v
```

The test suite uses local fixtures, including a short-lived loopback HTTP server. No GPU or live model is required. The proposed Windows/Linux workflow is in [`ci/tests.yml`](ci/tests.yml). It is a template, not an active GitHub Actions check.

With a disposable Hermes profile, also run `hermes plugins validate . --json`. The known private import warning concerns `hermes_cli.local_runtime.endpoint.managed_root`. Do not hide it, patch Hermes, read key files or search arbitrary ports to make validation pass.

For code changes, include the failing case, the fix and the passing test command. Preserve opt-in behavior, the local-only command boundary and refusal to unload on uncertain state. Do not include personal paths, model names, prompt content, access tokens or unfiltered logs. Use the [security policy](SECURITY.md) for sensitive issues.

## Hardware reports

Use a dedicated, non-production Hermes Local Models router with no other clients. An isolated profile alone may still share a router. Stop if ownership is unclear. Do not use important work as the test prompt.

1. Record OS, Hermes version, GPU, driver and sensor method. Set `mode: process_only` and confirm the editor's exact basename is watched. Run `/vram-guard doctor` before turning on the monitor.
2. With the editor closed, start a long local reply. Open the editor while it streams. Check that the reply completes normally and no unload is attempted while busy.
3. With the editor still open, measure free VRAM at idle, then again after the router reports the model unloaded. Note the time and any other GPU activity. A router acknowledgment alone is not a VRAM measurement.
4. Close the editor and send another local prompt. Check that the model reloads and responds. Repeat with the monitor off; it should not initiate an unload. Restore the test configuration.
5. Use the [hardware report form](https://github.com/Kushygrows/vram-guard/issues/new?template=hardware-report.md). Report failures too. Mark missing observations unknown rather than assuming success.
