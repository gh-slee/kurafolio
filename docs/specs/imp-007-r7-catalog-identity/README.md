# IMP-133: Snapshot importer identity for combined catalogs

This supplements the [frozen IMP-007 r7 bundle](../imp-007-r7/README.md). The
owner approved it on 2026-12-27 under Gate A of
[IMP-133](../../../tickets/IMP-133.md).

## Why it exists

The sealed synthetic vectors give the parser v2 importer and the snapshot importer
the same `plugin_id`, `synthetic.qa`. Catalog v1 allows one ACTIVE installation per
plugin and capability, so one catalog cannot hold both as ACTIVE. The combined
import case A07-01 needs both.

## Scope

The values below apply only to catalogs that hold both synthetic importers: A07-01
Part 1 (parser v2 and snapshot) and Part 2 (the same two, Wealthsimple and Bull
Bitcoin). Every other case keeps the sealed snapshot descriptor and profile.

## Replaced values

Only these three values change. The test helper reads this block.

```json
{
  "descriptor-snapshot.json": {
    "plugin_id": {
      "sealed": "synthetic.qa",
      "supplement": "synthetic.qa.snapshot"
    }
  },
  "wrapper-snapshot.json": {
    "installation_id": {
      "sealed": "a77987c5324720176b566fbd763a9eb3f96d1757de755da7ca0ea2f2bcfb47c1",
      "supplement": "f6a77e909ae68227118dcd251361d32b6c9cdfbd9a38a8bcc560899a4eeb224a"
    },
    "profile_digest": {
      "sealed": "a7c73f09ca2c85304305ac523674fbc2ec87dd96ff2df33157aafaf7bf5c7b92",
      "supplement": "d2d50d4f471765f42e07aac040fb2073edeb4d66df435b600ed5c143399a3333"
    }
  }
}
```

`provider_id` stays `synthetic.qa` for both importers. The parser v2 descriptor and
profile stay exactly as sealed. The installation ID is the SHA-256 of the canonical
descriptor. The profile digest is the SHA-256 of the canonical profile without its
`profile_digest` field. The tests recompute both.

## What stays sealed

- Every file in `docs/specs/imp-007-r7/` and `tests/fixtures/ingestion/oracle.json`
  stays byte-identical.
- The sealed `mixed-set-plan.json` and its dependent digests remain byte and codec
  vectors for the sealed identity. The combined booking is checked against the
  inserted rows and generation deltas of `mixed-set-expected.json`, not against its
  plan or receipt digests.
- Catalog v1 is unchanged. It still refuses two ACTIVE installations with the same
  plugin and capability.

No other alias is allowed. This is a synthetic test identity, not a product
importer.
