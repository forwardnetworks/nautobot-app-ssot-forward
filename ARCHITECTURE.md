# Forward Labs Integration for Nautobot — Architecture

## Goal

Build a Nautobot 3.2/3.3 SSoT integration that syncs Forward Networks data into Nautobot through the
`nautobot-ssot` framework:

- Forward API client boundary
- query and snapshot abstractions
- Nautobot SSoT `DataSource` entrypoint for sync work
- a small UI surface for configuration and execution visibility
- an operational UI with overview, status, configuration, diagnostics, and slice-detail pages
- a model registry for the first inventory/IPAM slice

Earlier branching/sharding protection is intentionally not carried over. Nautobot uses the SSoT
job lifecycle, DiffSync adapters, and explicit dry-run gates instead. Pagination and retry
protection are `forward-sdk`'s, not this repo's.

## Current Shape

```text
forward_nautobot/
  __init__.py
  fixture_support.py
  jobs.py
  views.py
  urls.py
  fixtures/
  integrations/
    forward/
      client.py
      adapters.py
      models.py
      registry.py
      runner.py
      jobs.py
      queries/
```

`template_content.py` adds a Forward panel to Device and Location pages for managed objects; it
reads only the profile columns it shows, and only for authenticated users who may view them.

## Principles

- Keep the repo as the system of record.
- Put integration boundaries in code, not in chat.
- Prefer small helper functions that explain intent over large unverified abstractions.
- Make the first working surfaces importable and testable before adding depth.
- Keep contract fields unnormalized: if a field shape needs to change, do it in NQE so the Python side can carry the raw contract through unchanged.

## Portable Hardening

The most useful hardening patterns for this repo are contractual rather than platform-specific:

- Query identity is a contract. Runtime prefers repository-path or direct query-ID references,
  records the live query ID and commit ID, and uses `nqe-diffs` whenever a matching snapshot
  baseline and committed query ID are available.
- Missing bundled query paths fall back to packaged inline source through the async API.
  Inline slices run full queries because Forward diffs require a committed query ID.
- Device scope is a raw-contract and planner boundary. The plugin builds an exact current-device
  membership set from the bundled device query, then filters device-backed and shared rows from
  full-query or NQE-diff results. Shared query rows retain their raw `scope_devices` contributors.
- Cloud scope is account-first. The plugin loads current accounts, applies generic cloud-type and
  account-ID allowlists, and closes cloud-network and service rows over the selected,
  cloud-type-qualified account set.
  Saved cloud-query diffs detect relevant changes; native DiffSync receives a complete current
  source only when a change requires reconciliation.
- Native cloud target loading is restricted to the plugin's stable identity suffix. This keeps
  unrelated cloud inventory outside reconciliation, while plugin metadata updates merge with
  operator-owned `extra_config` keys.
- Saved bundle queries are unparameterized and primary-keyed because the Forward `nqe-diffs`
  endpoint does not accept query parameters. Inline fallback strips the primary-key annotation,
  uses the same query body asynchronously, and remains full-query-only.
- Filtered runs are create/update-only. A scope fingerprint invalidates stale snapshot baselines,
  and no filtered result may drive delete or deactivation reconciliation.
- Bundled query sources should stay versioned and drift-checked by the local release gate so query shape changes are visible before release.
- Bundled queries are published idempotently to the organization repository and audited against
  concrete committed source before runtime use.
- Support bundles should remain the canonical troubleshooting artifact, with both the full payload and a redacted shareable view.
- Replay tooling should be able to rebuild a dry run from a saved fixture or exported bundle without requiring live credentials.
- Request pressure stays bounded by `forward-sdk`, which owns pagination, retry and backoff, and
  rate limiting. What remains this repo's concern is the snapshot cache in `client.py`, the query
  index warmed before parallel dispatch, and the cap of two concurrent async submissions per
  dependency tier, which exists because Forward's submit endpoint destabilises above it.
- The local release gate should keep checking contract drift, wheel contents, release/tag state, and sensitive-content hygiene. Artifact publication is also initiated locally; the repository has no GitHub-hosted automation.
- The SSoT job lifecycle already covers run history, so there is no separate orchestration layer to recreate here.

## Current Boundaries

- `forward_nautobot/integrations/forward/client.py` adapts `forward-sdk` to this plugin's
  vocabulary. Transport is the SDK's: retry, backoff, rate limiting, pagination guards, the async
  NQE poll loop and the query library workflow all live there. What this module owns is the
  plugin's settings and query-spec shapes, the response reshaping its adapters expect, the
  snapshot cache, and the telemetry the SSoT job result persists.
- `forward_nautobot/integrations/forward/query_publishing.py` owns query add/edit/commit and
  exact committed-source verification.
- `forward_nautobot/integrations/forward/runner.py` turns a `ForwardSyncSpec` into a report for jobs/UI.
- `forward_nautobot/integrations/forward/adapters.py` holds the raw source store and the planned Nautobot write store.
- `forward_nautobot/integrations/forward/planner.py` turns bundled NQE rows into a raw ingestion
  plan across selected slices, builds current-device scope membership, and applies that scope to
  both full-query and NQE-diff rows.
- `forward_nautobot/integrations/forward/cloud.py` owns cloud account scope, saved-query diff
  detection, inline async fallback, and complete-source hydration for native Nautobot cloud CRUD.
- `forward_nautobot/integrations/forward/support.py` turns a report into a sanitized support bundle with raw row samples and adapter summaries.
- `forward_nautobot/integrations/forward/registry.py` defines the first model slices and the expected Forward query filenames.
- `forward_nautobot/integrations/forward/jobs.py` owns Nautobot job inputs, SSoT `DataSource`
  registration, and the sync job entrypoint. The run itself is the `sync.py` use case; the job
  parses its inputs, reads the persisted profiles and supplies `SyncDeps`.
- `forward_nautobot/fixture_support.py` owns the canonical seeded profile and packaged fixture lookup.
- Support-bundle capture remains part of the sync path so operators can share sanitized evidence
  when an ingestion run fails.

## Ports and Adapters

The plugin follows a ports-and-adapters layout. Files stay where Nautobot and the release gate
put them; each one belongs to a layer by what it does.

- **Domain** (pure, no I/O): `exceptions`, `models`, `profile`, `registry`, `delete_policy`,
  `drift`, `explain`, `normalize`, `metrics`, `write_contract`, `contract_diff`, `support`,
  `sync_policies`, `queries/`.
- **Ports**: `integrations/forward/ports/` (`forward_api`, `sync`, `profile`) and
  `integrations/datum/ports.py`. Each is a narrow module; `models.py` imports only
  `ports.profile`, so Django start-up and `migrate` never load the SDK. A port re-exports types,
  exceptions and constants, never a function: adapters get domain behaviour injected (the
  `SyncPolicies` object the composition root builds) or through a use case.
- **Use cases**: `planner`, `runner`, `cloud`, `health`, `architecture_audit`, `write_path`,
  `dry_run`, `query_publishing`, `sync`, `reporting`, `datum/export`. They take adapters
  injected.
- **Secondary adapters**: `client` (Forward), `adapters`, `diffsync_models`, `contrib_sync`,
  `managed` (DiffSync and contrib), `forward_nautobot/models.py`, `override_history`,
  `fixture_support` (ORM), and the datum `adapters`, `flag` and `bundle`.
- **Primary adapters**: the job modules, views, forms, urls, navigation, `api/`, `management/`.
- **Composition root**: `forward_nautobot/composition_root.py` is the one module that builds
  adapters. Optional or heavy adapters are imported inside its factories.

`tests/test_architecture_rules.py` holds the import rules: only primary adapters import the
composition root, nothing imports a re-exported name through a package facade, every port
re-export has a consumer, a port re-exports only classes and constants, and the composition root never imports
a job module or a facade.

Known coupling: `contrib_sync` is handed the Forward client, typed by the `ForwardApi` port, and
runs the cable and cloud reads itself; moving those reads into a use case is follow-up work.

## SSoT Pivot

The primary sync surface is now `ForwardInventoryDataSource`, a `nautobot_ssot.jobs.DataSource`
wrapper. It lets the SSoT app own run history, dashboard discovery, and dry-run semantics while
reusing the existing Forward planner, write executor, and support-bundle path.

The UI setup path is intentionally simple:

1. Create or update a saved connection profile in the Configuration page.
2. Review the Overview or Status page for readiness, supported slices, and the last snapshot
   baseline.
3. Run the SSoT job with the saved profile selected.
4. Use the support bundle and redacted shareable output if an issue needs to be reported.

```text
ForwardInventoryDataSource
  -> ForwardIngestionPlanner
     -> ForwardClient
     -> ForwardSourceAdapter
     -> NautobotTargetAdapter
     -> ForwardWritePlanner
  -> contrib_sync (nautobot-ssot contrib CRUD) only when SSoT dryrun is false
  -> support bundle pair
  -> SSoT Sync.diff / Sync.summary
```

The only registered sync job is `ForwardInventoryDataSource`. The fixture-backed dry-run helper
remains available for diagnostics and replay.

## Next Tranche

1. Expand object lookup coverage for any additional Nautobot object types introduced by future slices.
2. Expand ingestion tests around the SSoT job surface.
3. Use [`docs/03_Plans/active/2026-06-11-forward-nautobot-full-model-coverage-plan.md`](docs/03_Plans/active/2026-06-11-forward-nautobot-full-model-coverage-plan.md) as the implementation roadmap for broader model support.
4. Follow the hardening order in [`docs/03_Plans/active/2026-06-11-forward-nautobot-future-improvements.md`](docs/03_Plans/active/2026-06-11-forward-nautobot-future-improvements.md).
