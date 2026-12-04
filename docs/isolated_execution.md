# Linux execution (Bubblewrap)

Enable explicitly on a supported Linux host:

    sudo apt-get install bubblewrap python3 util-linux
    export DM_EXEC_BACKEND=bubblewrap
    unset DM_EXEC_DEMO

Restart the service. The isolation status reports available only after a real
namespace/marker/environment/workspace probe succeeds. If unprivileged user
namespaces are prohibited by the host, execution stays unavailable; do not
disable host security controls to make the probe green. No automatic demo
fallback is permitted. The dedicated CI job performs the real execution recipe
without an LLM or API key.

The guest sees selected read-only OS runtime directories, private /proc, /dev,
 /tmp and a disposable copy of the run workspace at /work. It does not mount
 the application data directory, home, /etc, /run, /var or Docker socket.
 Network namespace is always private, environment is cleared, and the guest
 uses the OS Python, not the application's virtual environment. Install desired
 libraries into the trusted OS runtime as an operator; package installation
 and network access inside the guest are not supported.

Execution is bounded by wall time, per-process CPU/address-space/process/file
limits, capped streaming stdout/stderr and monitored workspace entries/bytes.
Only regular non-linked files within limits are imported on successful exit.
Invalid output, timeout or cancellation does not import guest files. Aggregate
workspace checks are monitoring, not filesystem quotas; per-process rlimits
are not cgroup limits. This backend is intended for the personal Linux deployment,
not a hardened adversarial multi-tenant service. No microVM, seccomp syscall
allowlist, cgroup isolation or independent runtime-image audit is claimed.

The legacy explicitly opted-in subprocess demonstration remains available
when Bubblewrap is not selected. Never use it to run untrusted code.
