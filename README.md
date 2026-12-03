# Armory provider migration

The updater now uses Blizzard OAuth client credentials and the Forever profile API. This branch is a **verification-only migration**: the workflow tests authenticated retrieval in a temporary directory and does not commit snapshots or upload payload artifacts. Existing last-good files remain unchanged.

## Authentication and verification

Repository Actions secrets: `BLIZZARD_CLIENT_ID` and `BLIZZARD_CLIENT_SECRET`. They are passed only to the verification step. Tokens remain in memory, are reused until expiry, and are renewed once on HTTP 401. Credentials and tokens are never written to files or URLs. Redirects are refused.

The workflow runs hourly, manually, and on pushes to the migration branch. It runs all tests before `python verify_blizzard.py`. Verification reports fixed diagnostics only and deletes temporary candidates on exit. Fork PR tests do not receive secrets.

Run mocked tests with Python 3.12:
```sh
python -m unittest discover -s tests -v
```

## Data contract and freshness

The configured `name` is the full first name and surname. The URL is `/profile/wow/character/otheos-stormward`, with `namespace=profile-forever-us&locale=en_US`. The legacy `realm: normal` field identifies the expected ruleset; it is not sent as a realm URL segment.

The adapter fetches profile, equipment, statistics and specializations. It checks character IDs across documents and rereads the profile to reject a change during retrieval. Forever remains undocumented by Blizzard; the adapter fails closed on an unexpected shape.

Normalized schema `blizzard-normalized-v1` retains the core name, identity, level, items, numeric stats and talent groups used by validation and profile classification. It is **not a byte-for-byte replacement** for the third-party schema. Stats retain distinct measures (e.g. `strength_base`, `strength_effective`); unsupported presentation fields such as icons, renders and third-party enchant summaries are not fabricated. Equipment includes enchantments and item stats; talents retain talent IDs and ranks.

- `retrievedAt`: our download time; excluded from character-change comparisons.
- `sourceUpdatedAt` and `lastLogin`: Blizzard's last-login timestamp, a logout-related observation clock, not proof of current in-game state.
- No invented `fetchedAt` or `fromCache` values.
- `lastCharacterChangeAt` in status records a detected normalized-data change.
- Migration compares against the existing snapshot's `lastLogin`, never the unrelated third-party retrieval clock.
- Regressing or missing source time cannot replace a last-good snapshot. A continuing regression warns initially and fails at exactly 24 hours. An unchanged old logout timestamp alone is not a regression.
- Only the single unambiguous active talent group updates Holy or Protection. Historical equipment is never assigned to inactive talent groups. Missing historical profile files can be seeded from the previous valid snapshot.
- Failed authentication, malformed responses or incomplete multi-endpoint retrieval leave snapshots unchanged.

The update engine still persists stale timers when used with persistent local state. **Verification jobs are ephemeral:** they start from the checked-in status and do not persist new timers or new Holy/Protection observations across runs. This is not yet a replacement persistent data service.

## Publication blocker

See [DATA_POLICY.md](DATA_POLICY.md). Public Git payload publishing is disabled for Blizzard snapshots. A deletable store with retention, refresh/validation and removal handling is required before enabling persistent delivery. This PR neither deletes existing history nor claims that legacy public data is compliant.

## Developer references

Reviewed 3 December 2026:
- [Blizzard OAuth client credentials](https://community.developer.battle.net/documentation/guides/using-oauth/client-credentials-flow)
- [First-hand Forever API probes](https://mhuijskens.com/WoWForever/Api/)
- [Forever client types](https://jsr.io/@pinta365/blizzard-api/doc/wow-forever)
- [Statistics semantics tested against the game](https://blizzard.pinta.land/forever/character-statistics/)
- [Blizzard API terms](https://www.blizzard.com/en-us/legal/a2989b50-5f16-43b1-abec-2ae17cc09dd6/blizzard-developer-api-terms-of-use)

Blizzard is the API data source. This project is independent and is not endorsed by or affiliated with Blizzard.
