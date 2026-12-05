# Docker startup image checks

`operations.docker_update.check_on_startup` schedules one task after the
application startup hooks finish. HTTP readiness and bot connections do not
await registry access. A boot owned by the deployment supervisor skips the
automatic check, so verification or rollback does not schedule another update.
Manual updates still use the existing operation and timeout.

The automatic task has a 120-second wall-clock budget for Docker image
preparation, including pull retries and image metadata lookup. An error in a
successful HTTP progress stream is a failed pull, not permission to use a
stale tag. A failed check leaves the running image alone. The budget does not
cancel a handoff that has already begun; the existing supervisor independently
verifies the replacement or rolls it back.

The entrypoint checks configuration and gives optional private extension
refresh up to 20 seconds. A refresh timeout uses the currently installed
package rather than holding the application open indefinitely.
