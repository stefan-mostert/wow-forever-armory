# API data publication review

Reviewed 3 December 2026 against [Blizzard Developer API Terms of Use](https://www.blizzard.com/en-us/legal/a2989b50-5f16-43b1-abec-2ae17cc09dd6/blizzard-developer-api-terms-of-use).

The terms permit distribution to end users for personal use through the registered application, restrict distribution outside authorized applications, require confidentiality of API credentials, attribution without implied endorsement, and a privacy policy. They also require a maximum 30-day data lifetime or the documented WoW character-ID validation alternative, and deletion when required by a player or Blizzard. Registration and application naming requirements also need review before launch.

Engineering conclusion: public Git history and unrestricted payload artifacts are a poor fit for these retention and deletion obligations. This is an implementation review, not a legal determination that every public repository is prohibited.

This migration therefore:
- Publishes code and synthetic tests only; it adds no captured API fixtures.
- Verifies authenticated retrieval in temporary runner storage.
- Does not upload payload artifacts or print response bodies.
- Removes automatic Git publication from the migrated workflow and refuses Blizzard candidates in the legacy Git publisher.
- Preserves existing snapshots and history; their provenance and any required cleanup remain a separate review.

Before enabling persistent delivery, select a deletable store, implement refresh/expiry for every latest and Holy/Protection snapshot, handle invalid characters and removal requests, publish an accurate privacy policy, and confirm the registered application's intended distribution. Last-good retention during transient failures must be bounded by these requirements; the 24-hour stale warning policy does not replace the 30-day limit.

The temporary verification workflow does not offer a persistent public data service or refresh existing repository payloads.
