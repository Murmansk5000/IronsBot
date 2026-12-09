# Official Seer asset fallback

This trial applies to audited `pet_body`, `pet_head` and `mintmark`
assets. It does not declare missing release assets available. The lookup uses
the existing release manifest and the published Git blob; unrelated keys and
changed release blobs retain their current sources.

The pinned bundles come from DefaultPackage `20261120150210`, manifest
SHA-256 `32054a3e1d93c6dcd035a64b737eb213b078f96590065060ec4ed412c09f5c35`.
Compare decoded Texture2D RGBA bytes and dimensions to the published PNGs.
The web monster PNGs and same-path Sprite objects are not interchangeable
with the released Texture2D. Never use them as unverified substitutes.

Start the official download after the existing route fails or has waited two
seconds. Verify the pinned byte length and SHA-256 before decoding. Two
bundles may be prepared concurrently; waiters share work by bundle, and
recent verified images can be reused. This does not extend any renderer's
existing deadline or change placeholder/final image caching.

Successful portrait, head and mintmark materialization logs include a safe
asset key, the render trace, elapsed time and the route that returned the
image. These distinguish application memory/disk caches from source routes;
a source route can still use the underlying HTTP cache. Pet info and lucky
window draws separately report final image cache hits. No URLs or request
headers are logged.

To expand coverage, derive package and asset identities from the official
manifest and record published Git blob and RGBA evidence. Do not use a
mutable package index to authorize runtime decoding.
