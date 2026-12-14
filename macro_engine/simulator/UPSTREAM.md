# Simulator engine

Source: git@github.com:skynetcmg47/simulator.git
Commit: 2c0576852a94fbaf7cd04b6b4d144fe836040a8e

Core ADB, touch decoder, recorder, player, text bridge, Android keyboard, and
core tests are reused from this repository. Studio supplies profile identity
validation, keyboard setup/restoration, lifecycle management, and web UI.

Local changes: hidden Windows child processes, Android 14 display viewport
parsing, recording readiness notification, Windows-compatible APK build, and
explicit safe rebinding to an assigned managed profile at replay time.
Setup/error hints refer to Studio rather than the original CLI. Studio installs
and selects the helper automatically on profile startup and before text sessions.
Text insertion uses bounded, Unicode-safe payload chunks to stay below Windows
process command-line limits for long replacement values.

Original CLI and its host-specific tests are not part of this integration.

Studio version 3 adds raw input frame capture, initial slot/clock snapshots,
native monotonic-clock replay, hardware key and wheel preservation, and a
preloaded Android text scheduler sharing the touch timeline. Scheduled input is
bound to the native replay process lifetime. Capture and replay now stop through
their input channels instead of killing a pseudo-terminal ADB stream. Native
helpers and Android behavior verification fixtures live under `native/touch`
and `tests/android/macroverify`.
