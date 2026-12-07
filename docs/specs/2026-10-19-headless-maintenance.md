# Headless maintenance packet boundary

Status: `implementing`

Contract: `target`

Owner: headless integration and operations notification service

## Evidence and behavior

Upstream `9f1d3b93` registers command 41457, but its signed read and timestamp
threshold are superseded by independent client implementation evidence at
`QianChang927/SeerDatabase`, commit
`976ce5bff85ab82aa16a94781cdce731d1e8e376`:

- [ServerCloseNoticeController.as](https://github.com/QianChang927/SeerDatabase/blob/976ce5bff85ab82aa16a94781cdce731d1e8e376/Flash/RobotAppDLL/com/robot/app/control/ServerCloseNoticeController.as)
  registers 41457, reads `readUnsignedInt()` and computes remaining minutes
  relative to `SystemTimerManager.time`.
- [SystemTimerManager.as](https://github.com/QianChang927/SeerDatabase/blob/976ce5bff85ab82aa16a94781cdce731d1e8e376/Flash/RobotCoreDLL/com/robot/core/manager/SystemTimerManager.as)
  exposes uint seconds, creates dates using seconds multiplied by 1000 and
  advances the clock by elapsed milliseconds divided by 1000.

The integration accepts exactly one network-order unsigned four-byte integer
(`!I`), preserves the raw value and converts Unix seconds to an aware UTC date
through an explicit typed callback. No speculative future horizon is imposed.
Unsupported
payloads, observer failures and notification failures do not disconnect the game
client. Tasks belong to the existing application task owner.

The operations boundary can deliver a verified, timezone-aware future deadline
through the feature notice sender and `seer_maintenance_notice` subscription.
It deduplicates equal deadlines across workers in this service and permits
changed deadlines. Zero, expired and naive dates do not notify. Existing
notification opt-outs and routing remain owned by the established sender.

## Verification

- Decoder tests cover truncated/extended payloads and the full unsigned integer
  range, including values above 2^31, interpreted as UTC Unix seconds.
- Service tests use explicitly synthetic dates to verify Shanghai formatting,
  concurrency, corrected times, opt-out and delivery failure isolation.
- Client tests verify event registration, task ownership and observer isolation.
- A generated protocol-shaped fixture exercises the real packet handler,
  service and admin-notice sender together; it is not a live packet capture.

## Remaining acceptance gate

Protocol meaning is confirmed by the fixed client source above. Actual server
maintenance reception and delivery remain a live acceptance item. Generated
fixtures prove the implementation path, not a captured production event.

## Announcement and login readiness

Following the accepted upstream behavior (e702bccd), login no longer requests
the maintenance announcement or treats its presence as a reason to stop login.
Readiness comes from the actual authentication and game connection outcome.
Announcements remain available through ServerStatusService for open-server
queries, including when an old notice remains after the game has reopened.
Announcement availability does not control 41457 notification delivery.

## Recovery after observed game-side unavailability

The same TD key covers shutdown notices and service recovery. Recovery is
independent of the announcement. It requires at least ten minutes of verified
game-side unavailability across observations no more than five minutes apart,
without an intervening game login. Then a fresh login must stay on the same
connection for at least sixty seconds and receive a successful existing
read-only response at or after the threshold. Disconnects and timeouts
invalidate that connection's observation, not prove game unavailability.
No probe, heartbeat acceleration, or additional login is introduced.

The fixed client sources establish 41457 as a countdown, not a stop signal.
The inspected Flash socket-error parser did not identify a suitable stop code.
No production decoder submits unavailability evidence until a result's
game-wide meaning is verified. Timeouts and empty directories do not qualify.
The operations input for verified observations is exercised with isolated
fixtures; the real login callback alone cannot arm the notice.

The 2026-12-04 production log review (09:40 to 13:24 Beijing time) provides
negative evidence against using the scheduled deadline as the stop signal:
command 41457 was still received at 10:00:00 and recorded as expired, a fresh
game login succeeded at 10:00:25 and the same connection disconnected at
10:00:31, and the next successful game login was at 11:58:26. At 10:30 the
client raised empty-server-list errors, not a decoded maintenance result.
No explicit game-side stop response or server business error code was observed
in this window. The available logs do not establish whether such a response
exists on the wire. This cycle must not be replayed or used to arm a notice.

Runtime SQLite stores observations and pending confirmations within the
running process. A gap of more than five minutes breaks the evidence chain.
Pending deliveries can retry with the same durable key for 15 minutes in
the same process. Startup clears the previous process's observations and
unsent recovery notices, including queued deliveries. An in-flight send
remains uncertain and is not retried. The first login after startup cannot
reuse old outage evidence. The pool scope is derived from the login endpoint,
not an account. Shutdown notices retain their existing recovery policy.

Login diagnostics are local, rate-limited, and include only phase, attempt,
requested command, matching received command, raw header value and decoded
error code where the protocol treats the value as one. Timeouts and disconnects
do not manufacture headers; late matches are labeled. The diagnostic does not
log IDs, addresses, sessions, raw packets or exception messages.
