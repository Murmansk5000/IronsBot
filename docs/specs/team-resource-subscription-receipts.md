# Team Resource Subscription Receipts

This baseline fix keeps raw platform actor IDs out of subscription receipts and
lists. The team resource service owns receipt wording, the existing identity
service supplies verified QQ mappings, and the outbound adapters render mentions.

- Display a verified QQ number when one is available. A same-account, same-group
  official member without a mapping may be mentioned in the receipt only.
- Lists and out-of-scope identities use a neutral label when no QQ number can be
  displayed. OneBot receipts display the number without pinging; private receipts
  refer to the requester.
- The explicit subscription command and confirmation menu pass through the same
  structured message. Permissions, syntax, thresholds, and persisted actor
  references do not change. No migration or configuration change is required.

Verify platform-specific receipts, cross-group and cross-account isolation,
operation permissions, confirmation handling, and unchanged stored actor refs.
The change can be reverted independently without altering stored subscriptions.
