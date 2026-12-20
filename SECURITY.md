# Security policy

This is a preview. Only the latest prerelease is a target for fixes. Do not put it on a shared inference host.

## Reporting a problem

If available, use **Security → Report a vulnerability** on this repository. Otherwise open an issue titled **Private contact requested** with no technical details and ask the maintainer to arrange a private channel. Do not include credentials, full logs, model identifiers, prompts, paths or reproduction details in a public issue. Never send a runtime key.

## Trust boundary

- The monitor is off by default. An enabled plugin runs inside Hermes with the host user's permissions. Only use a trusted distribution, trusted system GPU utilities and a trusted local session. A process name is a trigger, not proof of identity.
- The only destination is the authenticated Hermes-managed IPv4 loopback router. The plugin has no configurable server URL. It needs one non-public ownership resolver and refuses to unload if that resolver or required telemetry is unavailable.
- The plugin can affect all local sessions sharing a model. It cannot prevent another client starting a request between the final check and the unload operation. Do not run two guards against one router.
- Stop monitoring with `/vram-guard off`. This cannot retract a request already sent. Disable the plugin with `hermes plugins disable vram-guard` and restart Hermes if needed. No model weights are deleted.

See [the protocol](README.md#unload-protocol-and-safety-boundaries) for the exact checks and limitations. Source review and automated tests are not independent security certification.
