# EDDN Validator: design

Status: **built and deployed**, 2026-10-13; last updated 2026-12-10. §1–§13 are the original plan; where a later section differs, the later one is right. Main changes: retention §15, §24, §25; rules §16, §17, §27–§30, §33, §36, §39; pairing §17, §22, §28, §33–§35; scoring §14, §22, §31; one card per version §21, plus all-versions cards §37; site §20, §26, §32; Outrider page §38; bad-data list §39; game releases and betas found automatically §40.

Research inputs, all in `docs/research/` (working notes, kept out of the public repository):

- `eddn-schemas.md` covers the EDDN schemas, the README rules, gateway and relay behaviour, and the rule IDs `GEN-*`, `COM-*` and so on, which this document refers to.
- `edmc.md` covers E:D Market Connector 6.1.x.
- `eddiscovery-eddlite.md` covers EDDiscovery 19.1.x and EDDLite 3.3.0.

---

## 1. Goal

When a developer of a new EDDN sender (or anyone else) picks an application and a version on a web page, the page shows a scorecard. The scorecard says how closely that application's EDDN output matches what the reference applications send. It also lists the documented EDDN rules the application breaks and how the application behaves on the network.

**Reference applications** ("the big four", originally the big three). Each one is a separate reference pool:

| Reference app | `softwareName` values | Version format | Notes |
|---|---|---|---|
| EDMC | `E:D Market Connector [Windows]`, `E:D Market Connector [Linux]` | SemVer, e.g. `6.1.2` (pre-release: `6.1.3-beta3`) | Windows and Linux are stored separately and pooled for comparison |
| EDDiscovery | `EDDiscovery` | 4-part, e.g. `19.1.11.0` | Has CAPI. Has per-docking dedup. |
| EDDLite | `EDDLite` | 4-part, e.g. `3.3.0.0` | No CAPI. Last release was 2025-05. |
| EDO Materials Helper | `EDO Materials Helper` | SemVer, e.g. `3.15.6` | Added 2026-10-13 as a mature, high-volume sender. Releases often, sometimes several a week. Research: `docs/research/edo-materials-helper.md`. |

Constraints:

- The web page is read-only. Its only inputs are the application and the version.
- The database account the web side uses has SELECT permission only.
- Scorecards can be shared by URL, and their results are cached.

---

## 2. What the research changed

These findings shape the rest of the design:

1. **Almost everything on the relay has already passed the JSON schema.** The value is in the README-only rules: about 60 machine-checkable rules are listed in `eddn-schemas.md` §23. It is also in matching the behaviour of the reference apps.
   - *Correction, 2026-10-14:* the live gateway now accepts arrays with repeated items, which the schemas forbid ("accepted temporarily", eddn.edcd.io). Rule GEN-040 checks for them.
   - The deployed gateway is ahead of every public branch, so the public `Settings.py` is no longer a reliable list of accepted schemas. See `docs/research/edcd-github-updates.md`.
2. **The reference apps disagree with each other a lot.**
   - EDD and EDDLite use a field **allowlist**, so they drop `Taxi`, `Multicrew`, `WasFootfalled` and any new Frontier field. EDMC uses a **blocklist** and passes those through.
   - Ship names differ in case: EDMC sends `cobramkiii`, EDD sends `CobraMkIII`.
   - Commodity `statusFlags` differ, and so does sort order.
   
   "Expected" (meaning all of them send it) therefore covers a fairly small core. Everything else is reported as a frequency comparison, and the comparison has to treat case and order as normalisation questions rather than errors.
3. **The reference apps break documented rules too.** For example:
   - EDD and EDDLite do not remove `Int_PlanetApproachSuite` (OUT-001).
   - EDMC sends empty `commodities` lists.
   - EDD sends `stationType: "Megaship"` rather than `MegaShip`.
   
   Documented rules are scored **absolutely**: a rule is a rule. The scorecard shows the reference apps' own failure rate next to each rule for context. A side benefit is that the scorecards for the big three themselves become a list of bugs that can be reported upstream.
4. **EDMC re-sends late.** Its persistent queue re-sends failed messages at the next start-up, possibly days later. Because of a bug it also retries HTTP 400 rejections indefinitely. Shipyard dedup is broken as well, so the same shipyard is re-sent on every `Shipyard` event. Stale and duplicate checks therefore have to be **relative to a reference baseline**, not absolute.
5. **The relay changes the `uploaderID` hash every 3 minutes.** Nothing can be tracked per uploader. All behaviour checks key on `softwareName`, version and content.
6. **The relay drops messages for slow subscribers** (`SNDHWM 500`). The listener must never block on the database.
7. **Releases:**
   - Pre-release status is not in the EDD or EDDLite version string. Only GitHub's `prerelease` flag shows it.
   - EDD 19.1.7 was withdrawn: it has a tag but no release.
   - EDDLite 3.1.0 installs may report `3.0.0.0`.
   
   So the reference versions come from the GitHub **releases** API, not from tags.
8. **Game branch:** `gameversion` 4.x and `CAPI-Live-*` mean Live, and 3.x and `CAPI-Legacy-*` mean Legacy. An empty or missing `gameversion` is classed as Unknown. EDMC does not filter Legacy data at all.

---

## 3. Architecture

```
                        tcp://eddn.edcd.io:9500 (ZeroMQ PUB, zlib JSON)
                                       │
                         ┌─────────────▼─────────────┐
                         │  listener (systemd)       │  recv thread → bounded queue
                         │  decompress, classify,    │  → writer thread: COPY batches
                         │  per-message analysis     │    (~1 s or 500 rows)
                         └─────────────┬─────────────┘
                                       │ rw role
┌──────────────────────────────────────▼──────────────────────────────────────┐
│ PostgreSQL 15                                                               │
│  messages (partitioned) · apps · app_versions · ref_versions · facts_*      │
│  pair_results · ref_profiles · scorecards                                   │
└──────▲───────────────────────────────────────────────────────────▲──────────┘
       │ rw role                                                   │ SELECT-only role
┌──────┴──────────────────────────────┐              ┌─────────────┴───────────┐
│ worker (systemd), scheduled jobs:   │              │ web (FastAPI, uvicorn)  │
│  retention (hourly)                 │              │ reads scorecards + app  │
│  github release poll (6-hourly)     │              │ list only; no compute   │
│  facts + pairing (every 5 min)      │              └─────────────▲───────────┘
│  reference profiles (hourly)        │                            │
│  scorecards (tiered schedule)       │                   reverse proxy (TLS,
└─────────────────────────────────────┘                   rate limit, cache)
```

Everything runs in Docker (§10), not systemd. There are four processes in one Python package, `eddn_validator`: the three above and `outrider`, the private ED Outrider page (§38).

- **The web process only reads finished scorecards.** It does no scoring, so it does almost no work for each request and has no expensive endpoint that could be abused.
- **All scoring happens in the worker.** The worker precomputes a scorecard for every active app version.

Stack:

- Python 3.11 or later (pinned to 3.11 with `uv`)
- `pyzmq`
- `psycopg` 3 (for `COPY` and pooling)
- FastAPI with Jinja2 templates (autoescape on)
- `PyYAML`
- `httpx` (for GitHub)
- `pytest`
- Plain numbered SQL migrations with a small runner. There is no ORM.

---

## 4. Ingest (listener)

1. **Receive.** A SUB socket subscribes to `''`. Each frame is decompressed with zlib, then parsed as JSON. Parsing errors are counted, never fatal. TCP keepalive is on. If no message arrives for 5 minutes, the listener reconnects.
2. **Classify.** Every message gets these fields:
   - `schema_name` (e.g. `journal/1`) and `is_test` (the `/test` suffix)
   - `event`
   - `event_type`: `journal/1:FSDJump`, `commodity/3`, `codexentry/1` and so on
   - `branch`: `live`, `legacy` or `unknown`, from `gameversion` (see §2.8)
   - `source`: `journal` or `capi`, from a `CAPI-*` `gameversion`. This applies to commodity, outfitting and shipyard.
   - `app_id`, from `softwareName`
   - `is_big3`: true if `softwareName` is one of the five reference names
   - `msg_ts` (`message.timestamp`) and `gw_ts` (`header.gatewayTimestamp`)
   - `subtype` (§6.2)
   - `content_hash`: sha256 of the canonical JSON of `$schemaRef` and `message`. This is used for the duplicate check.
3. **Per-message analysis** (field paths and documented-rule findings) is **not** stored. The scorer derives both from `payload` when it builds a card. This keeps rows small, and means changing a rule never requires a backfill.
   - Field paths are normalised: arrays become `[]`, and numeric object keys become `{n}`. Examples: `Factions[].ActiveStates[].State:string` and `StarPos[]:number`.
   - The per-message rules are the ones in `eddn-schemas.md` §23.
4. **Write.** A bounded in-memory queue feeds a writer thread that uses `COPY` in batches. If the queue fills because the database is slow, rows are dropped, the drop is logged and counted, and the receive thread keeps draining the socket. `apps` and `app_versions` (first seen, last seen, count) are upserted once per batch.

Strings from EDDN (`softwareName`, `softwareVersion` and every message field) are **untrusted input**:

- They are stored as-is.
- They are length-capped in the indexed columns: 128 characters for the name, 64 for the version.
- They are only ever rendered with escaping (§8).

---

## 5. Storage

### 5.1 Tables

| Table | Purpose | Key columns |
|---|---|---|
| `messages` | Every relayed message. Partitioned **by day** on `gw_ts`. | `id`, `gw_ts`, `received_at`, `msg_ts`, `app_id`, `software_version`, `schema_ref`, `schema_name`, `is_test`, `event`, `event_type`, `subtype`, `branch`, `source`, `game_version`, `game_build`, `is_big3`, `content_hash`, `payload jsonb` (the full envelope, as relayed) |
| `apps` | One row per distinct `softwareName` | `id`, `software_name`, `ref_group` (`EDMC`/`EDDiscovery`/`EDDLite`/null), `first_seen`, `last_seen` |
| `app_versions` | One row per app and version | `app_id`, `version`, `first_seen`, `last_seen`, `msg_count` |
| `ref_versions` | GitHub releases of the reference apps | `ref_group`, `tag`, `version` (mapped to header format), `published_at` |
| `facts_system` | Static system facts from reference apps | `system_address` PK, `star_system`, `star_pos`, `obs_count`, `conflict` bool, `last_seen` |
| `facts_body` | Static body facts from reference `Scan` messages | (`system_address`, `body_id`) PK, `body_name`, `static jsonb`, `obs_count`, `conflict`, `last_seen` |
| `facts_station` | Station facts | `market_id` PK, `station_name`, `station_type`, `star_system`, `system_address`, `system_seen`, `last_seen` (system columns added in migration 0008, §17) |
| `facts_market` | Recent market snapshots from reference apps (kept only for the pairing window) | `market_id`, `observed_at`, `source`, `commodities jsonb` |
| `pair_results` | One row per paired comparison | `message_id`, `gw_ts`, `pair_kind`, `fields_compared`, `mismatches jsonb` |
| `ref_profiles` | Reference statistics per bucket | (`event_type`, `subtype`, `branch`, `ref_group`) → `profile jsonb` |
| `scorecards` | Finished scorecards | (`app_id`, `version`, `range_days`) → `computed_at`, `card jsonb` |

The current schema is in `migrations/`.

### 5.2 Retention (hourly job)

*Superseded by §15, §24 and §25: every message is kept for 183 days.*

| Data | Rule |
|---|---|
| Reference-version messages from the big three | Keep the newest **3000 per (`softwareName`, `event_type`, `branch`)**, using the current reference-version list |
| Big-three messages from **non-reference** versions (old releases, betas, dev builds) | Keep the newest **5000 per (`softwareName`, version, `event_type`, `branch`)** |
| Messages from all other apps | Kept for 6 months. Whole daily partitions are dropped, which is cheap and avoids table bloat. |
| `facts_system`, `facts_body`, `facts_station`, `pair_results` | Rows with `last_seen` older than 6 months are deleted, on the same cycle |
| `facts_market` | Kept for 2 hours (it only serves the pairing window) |
| `scorecards` | Deleted when the app version has had no messages in 180 days |

Disk use is measured during Phase 1 (§11) before it's needed.

---

## 6. Analysis model

### 6.1 Layer 1: documented rules

The rules are kept in `config/rules.yaml`. Each one has an ID, the schemas it applies to, a severity (`error`/`warning`/`info`), a source citation and a check. There are three kinds of check:

- **Per-message** checks are evaluated by the scorer from `payload`. Examples:
  - GEN-020: a recursive check for `_Localised` keys, which catches `Genuses[].Genus_Localised`, the gateway's gap in journal/1.
  - GEN-001 and GEN-002: `gameversion` or `gamebuild` missing.
  - GEN-004: the CAPI endpoint does not match the schema.
  - GEN-025 and GEN-026: `odyssey` sent with a Legacy version, or `odyssey:true` with `horizons:false`.
  - COM-001, COM-002, COM-003, COM-007, OUT-001, CDX-001, FSD-001, APS-001, FCC-001 to FCC-004, and others.
  - GEN-030, `StarPos` inside the `SystemAddress` id64 cube (§6.5).
  - JNL-001, CodexEntry sent on journal/1.
- **Reference-fact** checks are evaluated by the pairing job (§6.4). They are reported as pairing disagreements, not as documented rules.
- **Behavioural** checks are evaluated by the scorer over the whole sample (§6.6).

Rules with no reliable check (for example CDX-002) are documented in the YAML but disabled until a check exists.

### 6.1a Schemas the design doesn't know about

EDDN keeps adding schemas. For example, `scanorganic/1` and `outfitting/3` have been accepted since July/August 2026, though no public branch registers `outfitting/3`. The listener stores every schema it receives, and every schema is evaluated:

- **Sent by any reference app:** the schema is taken as valid. It becomes a normal event type with reference profiles, and is scored like the rest. Only the generic per-message rules apply until it has its own documented rules (GEN-020 `_Localised`, GEN-030 id64, timestamps, `gameversion`, and so on).
- **Seen only from non-reference apps:** the schema is flagged as **"Unrecognised schema: not sent by any reference app"**, a warning shown on the scorecard. The messages are still checked against the generic rules, but there's no reference to compare structure or values against.
- **Seen from no one until now:** the scorecard says so, as a prompt to add documented rules for it to `config/rules.yaml`.

### 6.2 Buckets and subtypes

Comparisons are made within a **bucket**, which is (`event_type`, `subtype`, `branch`). Subtypes are defined in `subtypes.py` as simple predicates. The initial set:

| event_type | Subtypes |
|---|---|
| `journal/1:Scan` | body kind (`star` = has `StarType`, `planet` = has `PlanetClass`, `belt` = neither) × scan class (`Detailed`, `AutoScan`, `NavBeacon*`, `Basic`) |
| `journal/1:FSDJump`, `Location`, `CarrierJump` | `populated` (has `Factions`) / `unpopulated`. For Location, also `docked` / `not docked`. |
| `journal/1:Docked` | `fleetcarrier`, `planetary` (surface/crater/settlement types), `orbital`, `other` |
| `commodity/3`, `outfitting/2`, `shipyard/2` | `journal` / `capi` (from `gameversion`) |
| everything else | `default` |

If a bucket has too little reference data, the comparison falls back to the parent bucket (`subtype = *`), and the scorecard notes that it did.

### 6.3 Layers 2 and 3: structure and values against reference profiles

The hourly **reference profile** job builds statistics per bucket from reference-version messages. The figures are kept per reference app, so EDMC (both platforms pooled), EDD and EDDLite each have their own.

**Structure: field presence.** For each normalised path, it records the fraction of the app's messages in which the path appears.

- **Expected**: every reference app that has enough data in this bucket sends the path in at least 95% of its messages. A reference app with no data in the bucket (EDDLite for CAPI data, for instance) is not counted.
- **Common**: sent by at least one reference app in at least 50% of messages.
- **Rare**: seen in reference data, but below 50% in every reference app.
- **Unseen**: never seen in reference data.

How each class is scored against the app under test:

| Class | Scoring |
|---|---|
| Expected path missing | Penalised in proportion to the app's miss rate |
| Common or rare path | Not penalised. Shown as a side-by-side frequency table (app % vs EDMC % / EDD % / EDDLite %). |
| Unseen path, allowed by the schema | Info only (it may be a new Frontier field that EDMC hasn't seen yet) |
| Unseen path that the schema would reject | Not possible, because the gateway already rejects it |
| Unseen path under journal/1 `additionalProperties:true` | Warning. A personal-data denylist match (GEN-034) is an error. |

**Values.** Each path also gets a value profile:

- **Type distribution.** `int` and `float` are both treated as `number`, because EDD writes integral doubles as `0.0`. The exception is where the schema says `integer`.
- **Strings:** if a path has at most about 200 distinct values across at least 500 samples, it is treated as an **enum**, for example `StarType`, `PlanetClass`, `StationType` and economy symbols. Otherwise a **shape signature** is used (letters, digits, symbols and the `$…_name;` form), keeping the top N shapes.
- **Numbers:** min, max, p1 and p99, whether values are integral, and decimal precision.
- **Arrays:** length distribution.

Checks on the app's values (severities as changed in §14 and §22):

| Check | Severity | Notes |
|---|---|---|
| Type not seen in reference data | error | For example, text in a numeric field |
| Value outside an established enum | warning | Matched case-insensitively first. A case-only difference is reported as **info**, naming which reference app uses which case (`Megaship` vs `MegaShip`, `cobramkiii` vs `CobraMkIII`). |
| Number outside the reference range by more than a margin | warning | |
| String shape outside the reference shapes | info | For example, a `$…_name;` symbol left in a commodity name |

### 6.4 Layer 4: same-object pairing

*Later changes: §17, §22, §28 and §33–§35.*

Big-three messages roll out of retention within hours, so pairing cannot wait until scorecard time.

- **Facts.** The worker runs every 5 minutes. It updates the `facts_*` tables from new reference-app messages, and keeps observation counts. A fact on which two reference apps disagree is marked `conflict` and not used.
- **Pairing.** In the same run, the worker pairs non-reference messages that are over 10 minutes old with the facts. Waiting 10 minutes means the reference side has had time to arrive, even if the new app reported first. Results go to `pair_results`.

The fields compared are defined in `facts.py` and `pairing.py`. **Only static fields are compared**:

| Pair kind | Key | Compared |
|---|---|---|
| system | `SystemAddress` | `StarSystem`/`System`/`SystemName`, and `StarPos` (exact on the 1/32 ly grid) |
| body | (`SystemAddress`, `BodyID`) | `BodyName`, `StarType`/`PlanetClass`, `MassEM`/`StellarMass`, `Radius`, `SurfaceGravity`, `Atmosphere*`, `Composition`, `Materials`, `Rings`, `RotationPeriod`, `AxialTilt`, `SemiMajorAxis`, `Eccentricity`, `OrbitalInclination`, `Periapsis`, `OrbitalPeriod`, `TidalLock`, `Landable`, `Volcanism`, `TerraformState`. Floats use a relative tolerance of 1e-6. **Excluded, because they change over time:** `MeanAnomaly`, `DistanceFromArrivalLS`, `WasDiscovered`, `WasMapped`, `WasFootfalled`. |
| station | `MarketID` | `StationName`, `StationType` (case-insensitive), and the star system it is in, for stations that don't move (§17) |
| market | `marketId` within ±5 min, same `source` | commodity name set (case-insensitive) and buy/sell prices. These are **soft**: they're reported, but weighted lower, because a market can tick between two players' snapshots. |
| navroute hop | each `Route[]` `SystemAddress` | name and `StarPos` against `facts_system` |

Faction and BGS pairing (influence and states within the same tick) is deferred: tick detection is unreliable. See §12.

### 6.5 id64 cross-check (GEN-030)

`SystemAddress` encodes the system's sector and boxel. Decoding it gives a cube that `StarPos` must fall inside. The check needs no reference data at all, so it works for every message, including Legacy and rarely visited systems.

Before this check is turned on, the decoder is **validated against `facts_system`**: every reference-app (address, position) pair must pass. If it doesn't, the check stays off.

### 6.6 Layer 5: behaviour

All behaviour figures are computed for the app's sample and for the reference apps over the last 2 days. **Only the excess over the worst reference app's rate is penalised.**

**EDO Materials Helper is left out of the stale and duplicate baselines** (decided 2026-10-13). It re-sends the newest journal with no age limit on every start-up, so its stale rate would make the baseline far too lenient. It still counts as a reference for structure, values, schemas and pairing.

| Check | Measure |
|---|---|
| Duplicates | The share of messages whose `content_hash` repeats within 24 h for the same app and version |
| Stale | `gw_ts − msg_ts` > 1 h (with distribution buckets: 5 min / 1 h / 24 h / older) |
| Clock skew / fake `Z` | `msg_ts > gw_ts + 5 min`. Offsets close to a whole number of hours are flagged separately as a probable local time labelled UTC (GEN-022). |
| Bursts | More than N messages of one event_type in one second from the same app and version (a sign of journal replay) |
| Unbatched FSS signals (not built) | FSD-002: runs of one-signal `fsssignaldiscovered` messages for the same system within a second |
| Legacy and beta leakage | The game-version panel (§7) counts and shows Legacy data, beta builds on live schemas (GEN-014), and missing `gameversion` |
| Out-of-order location context (not built) | Low weight. Messages that claim a system the same app's preceding FSDJump (within seconds) didn't report. This is loose, because uploaders cannot be told apart. |

### 6.7 Sampling and confidence

*The confidence ramp is now smooth (§31), and a card covers one version, with no ranges (§21).*

- **Scoring sample:** the newest **5000** messages per (`event_type`, `subtype`) for the selected app version, within the range. Counts and behaviour rates always use the **full** range.
- **Confidence:**
  - **fewer than 5** messages: **Insufficient data**. Counts are shown, but there is no score and no weight in the grade.
  - **5–29** messages: **Low confidence**. The bucket is scored and flagged, and gets half weight.
  - **30 or more:** scored normally.
- **Reference side:** a bucket needs at least 50 reference messages before it defines "expected" fields or enums. Otherwise only layers 1 and 5 apply.
- **Exception:** documented-rule failures are always listed, however small the sample.

### 6.8 Scoring

*Weights and the grade changed in §14.*

**Bucket score** (0–100) is a weighted mean of the layers that have data. Weights are configurable in `config/scoring.yaml`, and when a layer has no data the remaining weights are rescaled:

| Layer | Default weight |
|---|---|
| 1. Documented rules | 35 |
| 2. Structure (expected fields) | 25 |
| 3. Values | 20 |
| 4. Pairing | 10 |
| 5. Behaviour | 10 |

Within a layer, penalties come from failure rates, weighted by severity: an error counts in full, a warning counts half, and an info counts nothing (it is shown, not scored).

**Event-type score** is the message-weighted mean of its subtype buckets.

**Overall grade** is the mean of the event-type scores, with each event type weighted equally. Low-confidence types get half weight. It maps to a letter: A ≥ 90, B ≥ 80, C ≥ 70, D ≥ 60, F otherwise.

**Coverage** (event types the app never sent) is **not** counted in the grade. A specialised tool shouldn't be penalised for sending only what it is built for. It is still reported prominently, so that a missing type that *ought* to be there gets noticed. For each event type the reference apps sent in the range but this app didn't, the scorecard shows:

- how many reference messages there were;
- which reference apps send it (some are CAPI-only or EDMC-only, for example).

This lets a developer see straight away whether the gap is deliberate or a bug.

---

## 7. Scorecard contents

*Later changes: §21, §31, §32, §37 and §39.*

```
┌──────────────────────────────────────────────────────────────────────────────┐
│ MyNewTool 0.4.2            Range: 7 days   Computed: 2026-10-13 14:05 UTC     │
│ Overall: B (84.1)    12,406 messages · 9 event types · 1 low-confidence       │
├──────────────────────────────────────────────────────────────────────────────┤
│ Game versions: Live 4.4.1.0 97.8% · Legacy 3.8 1.9% · "" 0.3%                │
│ Schemas: live 99.1% · /test 0.9%      Branch mix flag: ⚠ sends Legacy data    │
├──────────────────────────────────────────────────────────────────────────────┤
│ Event type             Msgs   Score  Rules Struct Values Paired Behav  Conf   │
│ journal/1:FSDJump      4,210   91     100    95    88     97     70    ok     │
│ journal/1:Scan         6,005   78      92    71    80     94     —     ok     │
│ commodity/3 (journal)    611   88     ...                                     │
│ fssbodysignals/1          12   —      ...                            low      │
│ navroute/1                 3   —                                    insuff.   │
├──────────────────────────────────────────────────────────────────────────────┤
│ Not sent (seen from reference apps in range): codexentry/1, approachsettle... │
└──────────────────────────────────────────────────────────────────────────────┘
```

Each event type expands to show:

- **Rule failures:** rule ID, description and citation, the app's failure rate, and each reference app's own rate for comparison.
- **Field table:** each path's class, the app's frequency, and each reference app's frequency. Missing expected fields and unseen fields are highlighted.
- **Value findings:** type mismatches, values outside an enum (with case notes), and out-of-range values.
- **Pairing:** the number of objects paired, the agreement rate, and the fields that disagree most.
- **Behaviour:** duplicate, stale, skew and burst rates against the reference baseline.
- **Examples:** up to 2 offending messages per rule and 3 per pairing disagreement, as escaped JSON. `uploaderID` is already a hash from the relay. See Q3.

Versions are never mixed. The version dropdown lists the app's versions newest-first by `last_seen`, with message counts.

---

## 8. Web

*Later changes: §21, §37 and §38. The web role also reads `ref_profiles` (§29).*

- **Pages:**
  - `GET /` shows the picker.
  - `GET /card/{app_id}/{days}?v={version}` shows a scorecard. `days` must be one of 1, 7, 14, 30, 90 or 180, and anything else returns 404.
  - `GET /apps` and `GET /about/{layer}` were added later (§20).
  - `GET /about` explains the method.
  - Scorecards are shareable through these URLs.
- **Picker:** the full app and version list is **embedded in the page as JSON**, a few hundred entries at most. A small inline script filters it as the user types. Nothing typed is sent to the server, and **the server never sees free text**.
- **Unknown values:** a URL whose `app_id` or `version` isn't in `apps` or `app_versions` returns 404.
- **Database access:** only `scorecards`, `apps` and `app_versions`, through `eddn_ro`, which has SELECT permission only. The web container is never given the `eddn_app` credentials.
- **Caching:** an in-process TTL cache of 60 s, plus `Cache-Control: public, max-age=300` for the reverse proxy. Scorecards change only when the worker recomputes them.
- **Recompute schedule (worker):**
  - `1d` cards every 15 minutes;
  - `7d` and `14d` hourly;
  - `30d` and longer every 6 hours.
  
  A card is recomputed only if its app version has new messages since the last run.
- **Security:**
  - Jinja autoescape everywhere, and JSON embedded with `|tojson`.
  - A strict CSP: `default-src 'none'`, the inline script and style allowed by a per-request nonce, `img-src 'self' data:`, and no third-party assets.
  - Security headers: HSTS through the proxy, `X-Content-Type-Options` and frame-ancestors none.
  - The reverse proxy (nginx or Caddy) handles TLS and rate limiting per IP.

---

## 9. GitHub release polling

A worker job runs every 6 hours. It uses the unauthenticated releases API, or a token if one is configured.

| Ref group | Repo | Tag → header version | Take |
|---|---|---|---|
| EDMC | `EDCD/EDMarketConnector` | `Release/6.1.2` → `6.1.2` | latest **3** with `prerelease=false`, `draft=false` |
| EDDiscovery | `EDDiscovery/EDDiscovery` | `Release_19.1.11` → `19.1.11.0` | latest 3 non-pre-release |
| EDDLite | `EDDiscovery/EDDLite` | `Release_3.3.0` → `3.3.0.0` | latest 3 non-pre-release, plus a known-alias map (`3.1.0` → also `3.0.0.0`) |
| EDOMH | `jixxed/ed-odyssey-materials-helper` | `3.15.6` → `3.15.6` | latest 3 non-pre-release |

Releases API objects only. A tag without a release, such as the withdrawn EDD 19.1.7, is ignored. The mappings and aliases live in `config/reference_apps.yaml`.

**Residual risk:** anyone can send messages claiming to be `EDDiscovery 19.1.11.0`. The defences are:

- Reference profiles use presence thresholds (95%) and the minimum and maximum of each value.
- One report creates a fact, and conflicting facts are dropped.
- Neither defence is proof against a determined forger. This is accepted for now.

---

## 10. Deployment

**Target: Docker Compose on a home server** (Ubuntu 22.04, Docker 29.5 and Compose v5).

- **One image, several services.** The same image runs `listener`, `worker` and `web`, each with a different command. A one-shot `migrate` service applies SQL migrations before the others start. The worker runs its own scheduler loop, so there's no cron.
- **Database:** the server's existing `postgres` container (pgvector/pg15), whose data is on a separate data drive. It gets a dedicated `eddn_validator` database with its own roles.
- **Configuration:** `config/*.yaml` is **baked into the image**. Bind mounts would point at the server's filesystem, not this checkout, because the deploy goes through a remote Docker context. Changing the configuration only rebuilds the last image layer, which takes seconds.
- **Deploying from the dev machine:**
  - Use a Docker context over SSH: `docker context create dockerhost --docker host=ssh://user@your-docker-host`.
  - Then `docker --context dockerhost compose up -d --build`. This sends the local source to the server, builds there, and restarts only the services whose image or configuration changed.
  - All services share one image, so this also restarts the listener after any code change. Deploy one service with `up -d --build --no-deps web`.
  - Restarting the listener loses a few seconds of relay traffic, because the relay doesn't replay.
- **Root disk:** the server's root filesystem is nearly full, and Docker images and logs live there. So:
  - containers use `json-file` logging with `max-size`/`max-file`;
  - old images are pruned after deploys;
  - nothing large is written inside containers.
- The systemd notes below apply only if Docker is ever dropped. The only units that exist are the `mark-mine` timer's.
- **Configuration:**
  - `.env` holds the Postgres address and passwords (`PGHOST`, `EDDN_APP_PASSWORD`, `EDDN_RO_PASSWORD` and so on), the relay URL and an optional `GITHUB_TOKEN`. `.env.example` is committed, and `.env` is git-ignored.
  - `config/*.yaml` holds the rules, their details, scoring, retention and reference apps.
- **Database roles:**
  - `eddn_app` owns the database. The migrations, listener and worker use it. A separate read-write role would add nothing, because the worker needs DDL anyway for partition maintenance.
  - `eddn_ro` is the web role, with SELECT on the scorecard and app tables only.
  - A one-off `bootstrap` command creates both roles and the database, using admin credentials that only the `migrate` service receives.
- **Python:**
  - `requires-python = ">=3.11"`.
  - Development uses `uv` with 3.11 pinned.
  - The code also runs on 3.14.
  - The test host has system Python 3.10.12, which reached end of life in October 2026. That interpreter is not touched. `uv python install 3.11` puts a managed interpreter in user space, and `uv sync` builds the venv from it. The systemd units point at the venv's Python, so no system Python upgrade is needed.

Planned layout (the package was built flat, with no subfolders, and without `subtypes.yaml` or `pairing.yaml`):

```
pyproject.toml  .env.example  .gitignore
config/   rules.yaml subtypes.yaml pairing.yaml scoring.yaml reference_apps.yaml
migrations/   0001_init.sql …
src/eddn_validator/
    config.py db.py
    listener/   relay.py classify.py writer.py
    analysis/   paths.py rules.py id64.py profiles.py values.py
    worker/     scheduler.py retention.py github.py facts.py pairing.py scorer.py
    web/        app.py templates/ static/
tests/          (fixtures: EDDN repo test messages + captured relay samples)
deploy/         systemd units, nginx example
docs/
```

---

## 11. Build phases

| Phase | Deliverable | Why this order |
|---|---|---|
| 1 | Schema and migrations, the listener, retention, and `apps`/`app_versions`. Run it continuously. | Reference profiles need data, and the less common event types (dockingdenied, fcmaterials and so on) take days to build up. Also measures volume and disk use. |
| 2 | The GitHub poll and the rules engine (findings worked out when scoring, not at ingest), with unit tests against the EDDN repo fixtures | Pure functions, easy to test |
| 3 | Reference profiles, facts and pairing, and id64 validation | Needs Phase 1 data |
| 4 | The scorer and `scorecards`, plus a CLI to print a scorecard | Lets the scoring be tuned before any UI exists |
| 5 | The web UI | |
| 6 | Hardening: proxy config, CSP, load test, and the systemd units for the internet-facing host | |

---

## 12. Deferred / later ideas

- Faction and BGS value pairing (influence, states) once a tick detector exists.
- Trend view: a version's score over time, or between versions.
- Self-test: a sender submits to `/test` and gets a card within minutes. This mostly works already, since `/test` traffic is stored and scored.
- A curated SKU and module list for OUT-002, and a ship list for SHP-001.
- `outfitting/3` is live (its schema file is still master-only in the EDDN repo).
- **Older reference facts (done, §24).** Pairing can only check places a reference app has reported within the six-month window. If that gap turns out to matter, import only the reference apps' system, body and station facts (no messages) from older edgalaxydata.space archives. Measure first: how many other-app reports go unpaired because no reference fact exists.
- **External reference data was considered and dropped (2026-10-14).** Spansh is built from the same EDDN feed with looser filtering than the reference-app rule used here, so it would add little and could be circular, checking an app against its own earlier reports. Generated system names are already covered by the system-ID checks (§17). EDSM is never used: it imports EDDN data without filtering.

---

## 13. Open questions

- **Q1: Coverage in the grade?** *Decided:* not counted in the grade, but shown prominently with reference counts (§6.8).
- **Q2: Old and beta versions of the big three.** *Decided:* keep the newest 5000 per (app, version, `event_type`, `branch`). Superseded by §15.
- **Q3: Example messages on the scorecard.** *Decided:* yes, up to 2 per rule and 3 per pairing disagreement.
- **Q4: Where the listener runs.** *Decided:* Docker on the home server, the same host as Postgres.

---

## 14. Calibration on real traffic (2026-10-13)

These changes to the plan above came from scoring real apps and checking every surprising finding.

**Rules**
- **CDX-002 is disabled.** The journal `CodexEntry` event now carries `BodyID` itself, so the README rule (BodyID only alongside BodyName) is out of date. Every reference app was "failing" it.
- **Squadron carriers** have 4-character IDs (FCJ-003).
- **GEN-026** (odyssey true with horizons false) skips CAPI data. There, horizons is worked out from the station, as the commodity README says.
- **GEN-030 (StarPos inside the boxel its SystemAddress encodes)** is an **error**-level per-message rule. The decoder put all 14,791 positions the reference apps reported inside the right boxel, with zero tolerance.

**Pairing**
- Station types are normalised (EDDiscovery writes `Bernal` for `Ocellus`, and `Unknown` for types it doesn't know).
- Station names that are localisation symbols (`$Operations_…`, mission megaships) are skipped.
- Pairing waits until the facts have caught up, so it never compares against half-built facts.

**Values**
- **Open-ended fields are never checked against a value set or range:** names, timestamps and IDs. Navigation-beacon scans repeat one timestamp and system for dozens of bodies, which made those look like closed sets.
- **Closed-set values are accumulated** (`ref_values`) from every reference message over six months, so rare but real values become known.
- **An unfamiliar value is a warning only if its format is new.** A localised name or free text where references send `$symbol;` or CamelCase counts. A new member of a known form (`NaturalDisaster`, star type `H`) is just noted.
- **Numeric warnings are only for units-scale or sign errors** (beyond 100 spans). Physical and economic values have long tails.

**Behaviour**
- **Baselines are per event type.** For example, about 15% of `fssallbodiesfound` messages are duplicates for every app.
- **EDO Materials Helper is left out of all behaviour baselines.**

**Scoring**
- **Pairing weight raised from 10 to 20** (rules 30, fields 20, values 20, pairing 20, behaviour 10). On real data it's the strongest signal, and it's what EDDN consumers care about.
- **The overall grade weights event types by message count** (low confidence counts less: §31). With equal weights, Elite Warboard got an A even though 28% of its largest event type had wrong positions.

**Not stored**
- Per-message paths and findings are computed from `payload` by the scorer. They aren't stored at ingest (§4.3).

**Running**
- Each worker run scores the app versions with new messages and refreshes every card at least every 6 hours.
- The first full pass scored 167 app versions (899 cards) in about 6 minutes.

---

## 15. Keeping the reference apps' history (2026-10-14)

**What changed:** the reference apps' messages are no longer cut to the newest 3,000 per event type. Every message is kept for 183 days.

**Why:** facts, profiles and rules can then be rebuilt from history whenever their logic changes. Estimated total at the full window: about 645 GB (the owner's limit was 700 GB at the time).

**Size guard:**
- If the database passes 650 GB (`config/retention.yaml`), the hourly retention job removes the reference apps' oldest days, oldest first, and compacts each of those day partitions. *Changed 2026-10-14:* the trigger is now free space on the database drive (below `min_free_gb`, 60 GB; the owner keeps at least 50 GB free), seen through a read-only mount in the worker; the 650 GB cap is gone (`size_cap_gb` is optional), and the newest 7 days are never trimmed.
- Other apps' messages are never touched.
- The guard is skipped while an archive import is running, unless free space falls below `hard_min_free_gb` (§25).

**Keeping the jobs fast at this volume:**
- **Profiles** read each (reference app, event type, branch) bucket newest-first through `messages_big3_idx`, within 30 days, and only the current reference versions.
- **Behaviour baselines** use the last 2 days.
- **The scorer** samples per event type through `messages_app_idx`.
- **Scorecards for the reference apps themselves** cover the last 7 days only (§21).
- **The facts job** skips archive-imported rows (`received_at = gw_ts`), whose facts were folded in during the first import pass.

**Archive history** is filled in two passes:
1. **`import-archive`:** other apps' messages, plus the reference apps' facts.
2. **`import-archive --reference --until <before today>`:** the reference apps' own messages. It first removes the partial reference-app data held for those days. Rows it has already imported are kept, so it can resume. Progress is recorded in `archive_reference_imports`.

Pairing pauses only during pass 1. `pair-backlog` pairs the imported history without the worker's per-run time limit.

---

## 16. Rules added from EDCD GitHub research (2026-10-14)

Source: `docs/research/edcd-github-updates.md`.

| Rule | Severity | What it checks |
|---|---|---|
| GEN-040 | warning (was error, §27) | No repeated items in arrays the schemas mark unique. On real traffic it fires for most busy senders, the reference apps included. |
| GEN-014B | warning | Known beta builds on live schemas. Frontier's betas no longer say "beta". The build Frontier reused for a live release (r330116) is excluded. New betas are found automatically (§40). |
| GEN-041 | info | MarketID 2⁶⁴ − 1 (the game's no-market value). |
| OUT-003 | warning | Repeated module `id`s in `outfitting/3`. Names legitimately repeat. |
| SCO-001, 002, 004, 005 | | `scanorganic/1`: `Body` not renamed, empty `BodyName`, latitude/longitude out of range (also codexentry and approachsettlement), Variant not of the Species (info). |

**Behaviour:** identical messages re-sent 25–150 s apart are shown as "retrying sooner than EDDN's 1-minute minimum". They're noted, not scored. Most of EDDI's duplicate docking and location messages are of this kind.

---

## 17. Data-integrity checks (2026-10-14)

EDDN consumers care most about data put in the wrong place: a system name with another system's address, or a body or station filed under the wrong system. These checks target that.

**Checks that need no other app** (per-message rules in `rules.py`, decoding in `id64.py`):

| Rule | Severity | What it checks |
|---|---|---|
| GEN-030 | error | `StarPos` falls inside the boxel its `SystemAddress` encodes (§6.5). Positions too large to be real (garbage or overflowed values) fail instead of crashing the check. |
| GEN-033 | error | A generated (procedural) system name matches its `SystemAddress`. The name decodes to sector, mass code and index (index = a + b·26 + c·26² + n1·26³, 128 boxels per axis, N2 as the high part). Hand-made names (" Sector", " Dark Region", ICZ and named systems) are skipped. Validated on 4.7 million systems with no false failures. |
| GEN-035 | warning | A body's name starts with the system it is reported in, for generated system names. Catches a stale location after a jump. |
| GEN-032 | warning | `StarPos` [0,0,0] for any system other than Sol. |

**MarketID ranges.** These follow EDDiscovery's and Spansh's classification:

| Range | Meaning | Handling |
|---|---|---|
| below 127,000,000 | No real station | GEN-043, warning: test data on a live schema, or an ID damaged in a 32-bit field |
| 127,000,000–127,999,999 | Shared placeholder for instanced Operations stations | GEN-042, info; never used as a station fact |
| 3.4×10⁹ | Rescue ships | Not paired on station details (§36) |
| 3.6×10⁹–3.94×10⁹ | Megaships and fleet carriers | The type decides whether it moves; the range only when the type is unknown (§28) |
| 3.95×10⁹ and above | Colonisation; from 4.2×10⁹, colonised stations, many beyond 32 bits | 3.95–4.0×10⁹: temporary, not paired (§34). From 4.2×10⁹: system compared only within 7 days (§35) |
| 2⁶⁴ − 1 | The game's "no market" value | GEN-041, info; filtered out before any database write (`facts.db_int`), since it doesn't fit a signed bigint |

An ID beyond 32 bits is real data, not a JavaScript precision bug, so it is never flagged by itself.

**Station system pairing.** `facts_station` records which system each station is in (`star_system`, `system_address`, `system_seen`), learned from reference-app `Docked`, `Location`, settlement, market, outfitting and shipyard messages (conditions in §28 and §35). When another app reports a station that doesn't move, the system it gives is compared with that fact. Facts learned before migration 0008 are filled in by `backfill-station-systems`.

---

## 18. Indexes for the history import (2026-10-14)

With six months of reference-app history, pairing slowed to a crawl: finding the next unpaired other-app message meant walking every reference row in id order. Two partial indexes fix that:

| Index | Columns | Predicate | Used by |
|---|---|---|---|
| `…_other_id_idx` | `(id)` | `NOT is_big3` | Pairing: the next other-app messages after the watermark |
| `…_live_ref_id_idx` | `(id)` | `is_big3 AND NOT is_test AND received_at <> gw_ts` | Facts job: the next live reference messages, skipping archive rows |

Plus `last_seen` indexes on the three facts tables and `gw_ts` on `pair_results`, for the hourly retention deletes.

**These exist on each partition only, never on the parent table.**
- A parent-level `CREATE INDEX` waits for a lock on all of `messages` and queues every insert behind it. One attempt blocked the listener for 7 minutes.
- `CONCURRENTLY` waits for every open transaction before each phase, which during an import means hours.
- The planner uses each partition's own indexes when it scans that partition, so queries on `messages` get the same benefit.

`create-indexes` (`indexes.py`) builds them one partition at a time with `SET LOCAL lock_timeout '10s'`, retrying a busy partition later instead of queueing. `partitions.ensure_partitions` adds them to each new partition as it is created, while it is still empty.

**Rule for future changes:** no parent-level DDL on `messages` while anything writes to it.

---

## 19. Code-review fixes (2026-10-14)

A multi-agent review found 18 bugs, all fixed with tests (175 tests pass):

- **Bad input that could crash a job:** timestamps outside Python's range (`OverflowError` in `parse_ts`); an unhashable `BodyID`; integer and float overflow in `facts.same`, `valid_pos` and the value accumulator; NUL characters in a version in the URL (now a 404).
- **Listener:** any unexpected error is logged and counted instead of stopping the receive loop. Header strings with lone surrogates or NUL characters are cleaned before they reach a column.
- **Storage:** `register_apps` no longer burns `apps` id sequence values on every batch.
- **Pairing and facts:** an advisory lock stops two pairing runs from overlapping; `pair-backlog` waits for it rather than exiting.
- **Behaviour:** the reference burst count covered all stored history while the other baseline rates covered 2 days, which inflated the burst allowance; it now uses the same 2 days.
- **Archive import:** a line split across a bz2 block boundary is no longer lost, and the reference pass runs newest-first, so the most useful days arrive first.
- **Scheduling:** reference apps' own versions are included when choosing which cards are due. An archive import's heartbeat older than 3 hours is treated as a crashed import, so pairing and the size guard can't stay paused forever.
- **Partitions:** creation uses `IF NOT EXISTS` and a lock timeout, so a busy table can't stall the worker.
- **Web:** the last inline `style` attribute was removed so the nonce CSP holds.

Problems found in operation and fixed along the way:
- psycopg connections are autocommit by default with explicit `transaction()` blocks. Before that, nested savepoints held a lock on `messages` for 6 minutes during an import.
- Server-side TCP keepalives are set through libpq options, so a killed container can't leave a COPY session holding locks.
- The reference import pass registers apps on its own connection, so it doesn't hold `apps` row locks for a whole file.
- Facts upserts are sorted by key, which removed deadlocks between parallel import workers.

---

## 20. Site additions (2026-10-14)

- **Versions on each scorecard:** the bottom of every card lists every version of the app seen on EDDN, highest version number first, with grade, score, message count and first and last seen dates. Each links to its own card.
- **Current version beside each name** on the All applications page and in the front page's new-applications list.

- **Front page:** applications first seen in the last 30 days, A–Z, each linking to its all-versions card, or the newest graded version's card (§21, §37).
- **`/apps`:** every application A–Z in three columns, with its letter grade and numeric score. Both lists come from the database on each request (through the 60 s cache), so new applications appear without a deploy.
- **Hover explanations:** every underlined field on a scorecard explains itself and, where it helps, breaks the number down (texts in `web_tips.py`). They work on hover, keyboard focus and tap, in a fixed-position box so scrolling tables can't clip them. Event type and message count have none, by request.
- **`/about/{layer}`:** one plain-English page per layer (rules, fields, values, pairing, behaviour). The lists are built from `config/rules.yaml`, `config/scoring.yaml` and the compared body fields (`about.py`), so they can't drift from what is checked. Only the wording is hand-written.
- **Logo and favicon:** an original orange hexagon with a tick, in the style of the game's interface but not Frontier's trademark. `static/logo.svg` is the source; the 32, 180 and 512 px PNGs were rendered from it. It appears in the header of every page; `/favicon.ico` serves the 32 px PNG.

---

## 21. One scorecard per version (2026-10-14)

**What changed:** the six time ranges (1, 7, 14, 30, 90 and 180 days) are gone. Each app version has one scorecard, over every message from it still on file.

**Why:** most versions are short-lived, so several ranges held the same messages and showed identical cards; picking a range looked like it did nothing. A version is the unit a developer cares about, and one card per version makes versions directly comparable.

**How:**
- The scorer's window for other apps is `ALL_DAYS` (3650 days). Retention keeps about six months, so that means "everything on file"; a version older than that is scored on its most recent six months.
- **Reference apps keep a 7-day window.** A reference version can have tens of millions of messages (EDMC 6.1.2: 58 million), and counting duplicates, bursts and re-sends across all of them hourly isn't worth the load. Their cards say "last 7 days".
- `scorecards` keeps its `range_days` column, which now holds 3650 or 7. Scoring a version deletes any cards it has for other windows, which cleared the old per-range cards as each version was rescored.
- The card shows the date of the oldest message it covers ("all messages on file (since …)").
- **Addresses:** `/card/{app_id}?v={version}`. The old `/card/{app_id}/{days}?v=…` addresses return a 301 redirect to it, so shared links keep working.
- The `scorecard` command lost its `--range` option.

This supersedes the per-range parts of §6.7 (sampling within the range), §7 (the mock-up's range), §8 (the card URL and recompute tiers) and §15 (reference cards covering 1 and 7 days).


---

## 22. Second review fixes (2026-10-14)

A second multi-agent review (six areas, each with an independent verifier) confirmed 31 findings. All are fixed.

**Archive import**
- **Cut-off downloads are retried, not recorded as done.** `http.client` returns a short body silently when the server closes early, so `stream_lines` now checks the byte count against `Content-Length` and that the bzip2 stream reached its end. Either failing raises `IncompleteDownload`, and the file is retried.
- **Reference pass:** the file list is fetched (with retries) before any reference-app rows are deleted; `--reference` refuses `--category` and `--no-test`, which would delete whole days but re-import only part of them.
- **Message counts** (`app_versions.msg_count`) are added in the file's own transaction (§25), and the live rows a reference pass replaces are subtracted, so neither retries nor the reference pass double-count.
- One unparseable line no longer fails a whole file; a killed worker process now fails the run (`ProcessPoolExecutor`) instead of hanging it; the first pass streams its messages in chunks instead of holding a whole file in memory.
- `followups.py` retries every step (24 times, 5 minutes apart) and treats files that still failed as a reason to retry the day.

**Robustness against hostile messages**
- Digit runs in system names and game versions are bounded before `int()` (Python refuses more than 4,300 digits), and `rules.evaluate` skips a check that raises, so one message can no longer abort a scorecard or the hourly profiles job.

**Scoring** (these change grades)
- **Duplicates** mean the same thing for the app and the reference baseline: an identical message within `duplicate_window_hours` (24) of its previous copy. Before, the app was measured over everything on file and the baseline over 2 days.
- **Known fields accumulate** (`ref_paths`, migration 0009), like known values, so a rare but real field (a station's damage state) no longer flickers between "known" and "no reference app sends this".
- **Behaviour baseline:** a reference app that never sends an event type no longer lends it its overall rates; overall rates are used only when no reference app sends enough of that type.
- The baseline uses the scorer's thresholds from `scoring.yaml` instead of its own copies.
- A field the reference apps only fill with fractions (0..1) holding a value above 2 is a warning (a percentage, a units error the span test missed).
- A Legacy branch that the newest-messages sample missed gets its own sample, instead of a row with "ok" confidence and no score.
- Cards of versions whose newest messages are over 30 days old say they are compared with today's reference apps.
- Reference-app versions that stop sending lose their 7-day card instead of keeping a frozen one.

**Facts and pairing**
- Body facts come from the live game only, and Legacy scans aren't paired against them (Legacy planets differ).
- A disputed system is cleared when a later batch's observations (3 or more, from two reference apps) all agree, and a `[0,0,0]` placeholder position no longer disputes a real one.

**Rules:** GEN-035 needs a word boundary (`… d13-1` is not a prefix match for `… d13-10 2`).

**Web:** version sorting recognises pre-release words only as whole words ("March" isn't "rc"), ranks alpha < beta < rc, and lets other suffixes tie with the bare number (the later-seen one ranks higher); cards and version lists have their own cache, so unknown addresses can't evict the list pages; malformed card addresses get the 404 page; an empty version string isn't treated as "no version".

**Operations**
- The listener reconnects after any socket error and exits (so Docker restarts it) if the receiver thread dies; ingest statistics for minutes when the database was unreachable are kept and written later under their own minute.
- The size guard never trims the last 7 days (today's partition is being written to; the week is what reference cards and baselines read).

**`messages_default` repair (manual).** If the worker was down for longer than `partitions_ahead_days`, rows for a day with no partition land in `messages_default`, and that day's partition can no longer be created. `ensure_partitions` now logs this and carries on with the other days, retention expires old rows from `messages_default`, and the worker warns while it holds rows. To move a day's rows into their own partition (briefly locks `messages_default` only):

```sql
BEGIN;
SET LOCAL lock_timeout = '10s';
CREATE TABLE messages_p20261020 (LIKE messages INCLUDING DEFAULTS);
WITH m AS (DELETE FROM messages_default
            WHERE gw_ts >= '2026-10-20 00:00+00' AND gw_ts < '2026-10-21 00:00+00' RETURNING *)
INSERT INTO messages_p20261020 SELECT * FROM m;
ALTER TABLE messages ATTACH PARTITION messages_p20261020
      FOR VALUES FROM ('2026-10-20 00:00+00') TO ('2026-10-21 00:00+00');
COMMIT;
```

Then run `eddn-validator create-indexes` for the partition's own indexes.

---

## 23. Database performance pass (2026-10-14)

Full analysis: `docs/research/db-performance-2026-10-14.md` (item numbers below refer to it).

**Done (no restart, nothing running was interrupted)**
- **A1:** `scorer._counts` carries the literal widest window, so a reference app's 7-day card prunes to 8 day partitions instead of scanning all ~190.
- **A2:** per-database settings (`ALTER DATABASE eddn_validator SET`): `work_mem` 64MB, `effective_cache_size` 16GB, `random_page_cost` 1.5 (SSD), `effective_io_concurrency` 200, `maintenance_work_mem` 1GB, `jit` off, plus `track_io_timing`, `log_min_duration_statement` 10s, `log_temp_files` 64MB and `log_lock_waits` for measuring. The profiles job runs its three big scans (buckets, baseline, bursts) without parallel workers and with `work_mem` 512MB.
- **A3:** `pair_results`: a partial index for the scorer's mismatch queries, and a BRIN index on `gw_ts` replacing the 419 MB btree (built `CONCURRENTLY`; listed in `indexes.PLAIN`).
- **A4:** facts lookups go in slices of 10,000 keys (`facts.lookup`, `facts.lookup_bodies`); larger `= ANY` lists flipped the planner to a full scan.
- **A5:** the station-system backfill names the reference apps' ids, so it uses `messages_big3_idx`.
- **A10 (part):** autovacuum thresholds on the facts tables, `apps` and `app_versions`.
- **A12:** the size guard's `VACUUM FULL` waits at most 30 s for its lock.

**Server restart, 2026-10-14 08:26 UTC** (settings written with `ALTER SYSTEM`, so they live in `postgresql.auto.conf` in the data directory): `shared_buffers` 4GB, `max_locks_per_transaction` 256, `max_worker_processes` 16, `max_parallel_workers` 8, `max_parallel_maintenance_workers` 4, `max_wal_size` 8GB / `min_wal_size` 2GB, `checkpoint_timeout` 15min, `wal_compression` lz4, bgwriter 1000 pages / 50ms / ×4, autovacuum cost limit 2000 and `autovacuum_work_mem` 512MB, `shared_preload_libraries = 'pg_stat_statements, auto_explain'` (plans of statements over 30 s are logged). The `pg_stat_statements` extension is installed in eddn_validator. Not done: `shm_size` (it needs the hand-made postgres container recreated; the code avoids parallel sorts instead).

**After the follow-up job's busy steps (2026-10-14, all measured on a quiet database):**
- **A6 done.** `Scorer._counts_and_behaviour` replaces the separate count and behaviour queries with one pass, and cards are built before the short transaction that swaps them in. Checked against the old path in one REPEATABLE READ snapshot per version (GameGlass 8.1.4, EDDI 5.0.2, EDMC Linux 6.1.2, a version with /test messages): identical results.
- **A9 done.** Per-partition extended statistics (`app_id`, `software_version`, `event_type`) and larger samples; `analyze-partitions` ran over all 191 partitions in about 13 minutes; new partitions get the statistics when created, and the worker's daily `analyze` job re-analyzes the last three days' partitions.
- **A10 done.** `apps` 976 kB → 16 kB and `app_versions` 4.4 MB → 88 kB (VACUUM FULL), `facts_body_pkey` 2,158 MB → 1,540 MB (REINDEX CONCURRENTLY, 4 minutes).
- **A7 and A8 on hold.** After the restart, EDDI 5.0.2's whole card takes about 76–80 s (220 s before the restart), and the queries those indexes target are only about 13 s of it; the rest is the per-event-type sample and rule evaluation in Python. Not worth 2.5 GB + 3 GB of indexes and the extra write work until `pg_stat_statements` shows otherwise. The A7 index definition is left commented out in `indexes.PARTITIONED`.

Measured (quiet database, EDDI 5.0.2, 2.85M messages): whole card 220 s before the restart → 76 s after it; count + behaviour queries 23 s → 13.5 s with A6. GameGlass 8.1.4 (113k messages): whole card about 11–12 s.

---

## 24. Pairing gap and older reference facts (2026-10-14)

**Baseline, before any older facts** (followups gap report, 15.5M other-app messages on file, Apr 16 to Oct 14):

| | Claims | With no reference fact | Distinct places unmatched |
|---|---|---|---|
| Systems | 16,516,443 | 4,950,936 (30.0%) | 1,255,035 (99.7% of these claims are generated names, covered by the system-ID checks) |
| Bodies | 6,038,062 | 2,359,462 (39.1%) | 2,171,476 of 4,565,433 distinct bodies (47.6%) |
| Stations | 2,409,204 | 133,211 (5.5%) | 14,509 |

A sample of four reference Journal.Scan days from 6–12 months back matched only about 1,100 unmatched bodies a day (exploration scans are mostly one-offs), so a full import of older facts was rejected. Instead, `import-missing-facts` reads the six months before the window (2025-10-16 to 2026-04-15) and stores reference facts only for places currently missing:
- systems and bodies, with `last_seen` set to the import time (static facts, kept by retention);
- for stations, only the system they are in (`star_system`, `system_address`, `system_seen` from the message), with no name or type, so pairing compares only the system.

After it: a full re-pair, a rebuild of other apps' cards, and the gap measurement again, to decide whether going further back is worth it.

**Result of the first pull (2025-10-16 to 2026-04-15, run 2026-10-14):** 1,274 files, 149.7M reference messages read, 476,040 fact rows stored (repeat sightings merged); then a full re-pair, the cards rebuilt, and the gap measured again:

| | Before | After | Change |
|---|---|---|---|
| Systems | 30.0% of claims (1,255,035 places) | 27.0% (1,214,039) | hand-named systems: 14,800 claims → 7,387 |
| Bodies | 39.1% of claims (2,171,476 places) | 36.4% (2,030,072) | about 141,000 bodies gained a fact (6.5% of the gap) |
| Stations | 5.5% of claims (14,509 places) | 4.1% (8,652) | 40% of the missing stations filled |

These facts have `last_seen` set to the import time, so retention removes any that no reference app reports again within six months.


**Pinned facts (2026-10-14, migration 0010).** `facts_system`, `facts_body` and `facts_station` keep one row per place, written only from the reference apps' messages. A `pinned` flag marks rows another app's report has been paired against: pairing sets it the first time a fact is used, and `pin-facts` (also run at the end of `import-missing-facts`) pins every fact the other apps' messages on file report. Retention never deletes pinned rows; unpinned ones still expire six months after a reference app last reported them. This keeps the facts other apps actually need, including everything the targeted pulls brought in, without keeping the tens of millions of bodies only reference users ever scan.

**Second pull, 2024-10-16 to 2025-10-15 (2026-10-14):** 2,555 files, 277.5M reference messages read, 313,089 fact rows stored, 0 failures; then re-pair, rebuild and gap measurement:

| Claims with no reference fact | Baseline | + 6 months | + 1½ years |
|---|---|---|---|
| Systems | 30.0% | 27.0% | 24.4% |
| Hand-named system claims | 14,800 | 7,387 | 3,959 |
| Bodies (distinct unmatched) | 39.1% (2,171,476) | 36.4% (2,030,072) | 34.0% (1,901,505) |
| Stations (distinct unmatched) | 5.5% (14,509) | 4.1% (8,652) | 3.1% (5,027) |

The owner first chose to stop here: each further year would add about 2 points of body coverage and only a few thousand stations and hand-named systems. All of these facts were then pinned with `pin-facts`. The pull was later extended back through 2022 (finished 2026-10-17): 20.9% of system, 32.2% of body and 2.6% of station claims have no reference fact.


---

## 25. Second bug sweep fixes (2026-10-14)

A Fable sweep of the code changed since §22 (six areas, each with an adversarial verifier) confirmed 28 findings, about 20 distinct. All fixed:

- **Size guard** (`retention.py`): a compaction that cannot get its lock stops the run (deleting more days would free nothing); each run first compacts any trimmed day still waiting (seen from its dead-row statistics); it waits for a running archive import unless free space is below `hard_min_free_gb` (52).
- **Archive import:** a file's version counts commit in the file's own transaction, and nothing after the commit can send a file round the retry loop again (no re-import, no double count); the reference pass subtracts the counts of the rows it deletes in the same transaction as the DELETE.
- **Facts:** `facts.store` writes systems and bodies in key order, like stations and `pin()`, so concurrent writers cannot deadlock; a disputed system is cleared only when two reference apps agree or the batch confirms the value already held; a station stored without a name or type (targeted pull) gets them from any later report; `pin_in_slices` pins millions of keys in short retried transactions.
- **Pairing:** a long run pairs in rounds and refreshes the facts between them, so messages arriving during a backlog run are not paired against hours-old facts.
- **Targeted pull:** the re-pair is checked to have reached the end (an import or catching-up facts makes pairing return quietly) and retried otherwise; every step after the import is retried like the follow-up job's; route-hop systems are targets too; before Update 14 (no `gameversion` header) a message with `odyssey: true` counts as live.
- **Follow-up job:** a day is imported only when as many files are listed as the day before (or after six hours of a short listing), since the reference pass deletes the whole day first.
- **Scorer:** each card gets its own timestamp (long-lived scorers in the rebuild threads); the duplicate window reaches back before the range, as the reference baseline does; the `NOT is_big3` predicate is off until the A7 index exists (`OTHER_APP_INDEX`).
- **Smaller:**
  - migration 0010 uses `SET LOCAL`, and the runner resets `lock_timeout` and `statement_timeout` before each migration;
  - the daily `analyze` job re-checks the last three days against their own end;
  - "newest … not graded yet" only appears for a version with messages still on file;
  - one-letter pre-release forms (`b4`) count only right before a number.

---

## 26. Clearer scoring pages (2026-10-15)

A reader read a 100% score next to a list of "outside the reference range" findings as a contradiction, and could not tell profile-based checks from per-message pairing. Changes:

- `/about` was rewritten around a plain-English summary of the five layers, each with what it is compared with. It adds how the grade is worked out, "How to read a scorecard", and an FAQ (100% with findings, why out-of-range is not an error, what pairing compares with, why six messages show up as eleven notes).
- Each `/about/<layer>` page opens with a "Compared with:" line.
- On the scorecard:
  - each detail section starts with a line saying what it compares against, linked to its About page;
  - severities read serious / minor / note, and notes are dimmed and marked "not scored";
  - the layer column headings link to their pages.
- `score_values` returns a summary (messages checked, distinct messages with any finding, messages with a scored finding). The Values section shows it as "N fields flagged across M of K messages checked", since one message can appear in several field rows.

---

## 27. Rule corrections from the reference apps' own failure rates (2026-10-15)

A rule that one trusted app breaks constantly while the others never do usually means a check that is too literal. Reviewing every rule the reference apps break more than 1% of the time:

- **APS-001 (MarketID with settlement data) was a false positive.** It took any `Station…` field as evidence of a market. For Guardian ruins the game writes an empty `"StationFaction": {}` into ApproachSettlement; EDO Materials Helper passes it through while the other apps drop empty fields, so EDO alone failed 9% (all 966 cases in a week were empty factions, 918 of them `$Ancient` ruins). The check now ignores empty station fields. EDDN's own ruins sample predates the empty field, which is why the tests did not catch it.
- **COM-005 is switched off.** CAPI markets only sometimes carry `statusFlags` (commodity README), so the check could not tell a correct market without flags from flags dropped by the sender; EDMC and EDDiscovery "failed" it on about half their CAPI markets.
- **GEN-040 is now minor (warning), not serious.** The repeats are real (the game lists some modules and ships more than once, and the schemas say senders must remove them), but EDDN's gateway only warns, and EDMC and EDDLite both send them.
- Confirmed genuine and unchanged: OUT-001 (EDDiscovery, EDDLite), CDX-003 (EDDLite, a note), GEN-023 (EDO's late re-sends, a note), GEN-042 (game data, a note). COM-002 (EDMC) was listed here too, wrongly: see §28.

## 28. Corrections from a read of EDDN's documentation (2026-10-17)

After the ruins case (§27), every schema README and the developer guide were read again for edge cases the checks get wrong. Six were confirmed against the data:

- **COM-002 (empty `economies`/`prohibited`) applies to journal-sourced markets only.** The README's advice is for Market.json, which has neither list, so a journal-based sender should leave them out. CAPI data can carry a genuinely empty list, so CAPI markets (gameversion `CAPI-…`) are no longer checked. EDMC's "failures" were all CAPI.
- **Moving stations are decided by type first.** Odyssey settlements (IDs 3.8–3.94e9) and crater outposts and ports (3.7–3.8e9) share ID blocks with carriers. The station-system comparison skipped them as if they could move, so those mismatches were never caught. Now carriers and megaships move, and so does a `SurfaceStation` with an ID in the carrier range: these are PowerPlay "Stronghold Carrier"s. Any other known type is fixed. The ID ranges decide only when the type is unknown.
- **Legacy messages pair on systems only.** Body facts were already live-only. Station and market facts are now live-only too (the Legacy galaxy has no Odyssey settlements or Colonisation stations, and markets differ), so Legacy messages are no longer compared against them.
- **GEN-005 also catches a journal gameversion copied into gamebuild.** The developer guide allows mirroring gameversion into gamebuild only for CAPI values.
- **FSD-001 compares times, not text.** A signal timestamp with more sub-second digits than the top-level one is the same moment.
- **SBC-001 respects "if it's in the source data".** A ScanBaryCentre with none of the orbital elements is what the game wrote. Only a partial set, with some elements kept and others dropped, is flagged.

The 2022 facts pull (§24) was restarted with this code so its re-pair uses it. Cards are rebuilt on the normal cycle.

## 29. Rule review against EDDN's documentation, and rule details on the technical page (2026-10-17)

A multi-agent review compared every rule with the documentation it cites (`EDCD/EDDN` at 4ad669bb, plus `develop` for scanorganic). Each finding was then challenged by a second agent, and the survivors were counted in seven days of messages (8.8 million from the reference apps). No reference app is affected by any of them. Changes:

- **GEN-027J** fails a journal/1 message without `horizons`, including one that sends `odyssey` alone. Every client's LoadGame carries Horizons, and only Odyssey can be absent (3.8 clients). This affected Journal Limpet (11,011 messages in the week) and EDFM Companion (182).
- **JNL-001** is now a note: journal/1 still lists CodexEntry, and its README only points to codexentry/1.
- **GEN-004** is now minor: the endpoint word is a SHOULD (Dev:258-259); the MUST NOT beside it is GEN-008 and GEN-009B.
- **COM-006** applies to CAPI markets only: it is the README's fallback for a sender that cannot read LoadGame.
- **GEN-043** skips /test schemas and catches negative MarketIDs. **GEN-041** also catches the no-market value rounded by a 64-bit float. **COM-003** also catches `$drones_name;`. **DCK-001** treats a blank StationName as empty. **NAV-001** is cited as implied.
- New **GEN-009** (minor): a journal gameversion with an empty gamebuild, or the reverse. New **GEN-009B** (serious): CAPI market or shipyard data carrying a journal build as gamebuild.
- **OUT-001** is now minor. The README's "remove ... (for historical reasons)" is a plain instruction, not a MUST, and the listing is not wrong: the module is on sale. EDDiscovery and EDDLite still send it (EliteDangerousCore's `CreateEDDNOutfittingMessage` keeps every weapon, internal and armour item), in about 57% of their outfitting messages, so they are still flagged.
- FCC-003 stays as it is: the schema rejects `locName` in well-formed entries, but a whole market dumped into `Items` passes the gateway.

Of the review's own findings, only GEN-027J and JNL-001 matched a message that week (OUT-001 was lowered afterwards, on a separate question).

The technical page now opens each rule into what it checks exactly (exceptions included), a failing and a passing example, and how often each reference app fails it. The rates are read from the reference profiles, which migration 0011 lets the web role read. The examples live in `config/rule_details.yaml`, and `tests/test_rules.py` runs each one through the real checks. A failing example must raise the rule and a passing one must not, so the page cannot drift from the code. Every enabled rule must have an entry. The page also gained sections on what pairing compares and on what the gateway already rejects.

## 30. Severity standard made consistent (2026-10-17)

The stated standard is now: **serious** when the rule is a MUST, or breaking it leaves the data wrong for listeners, and the check is reliable. **Minor** when the check is a heuristic, or the rule is a SHOULD or a plain instruction. **Note** for advice, and for timing rules the behaviour layer already scores. Applied:

- **GEN-022** (future-dated) is now a note, like GEN-023 (late). The behaviour layer measures both with the same thresholds, so a future-dated message was being penalised twice.
- **GEN-034** (personal data), **COM-002** (empty lists, journal-sourced), **GEN-010** and **GEN-011** (softwareName, softwareVersion) are now serious. Each is a MUST, checked reliably. On the current cards they affect one app (GEN-034), EDDI and older EDMC cards (COM-002; EDMC's clear on rebuild, being CAPI), and nobody (GEN-010, GEN-011).
- **COM-001** and **FCJ-001** stay serious without a MUST behind them, because the data is wrong for listeners: `$gold_name;` does not match `gold`, and CAPI materials data has a different shape from FCMaterials.json. OUT-001, a plain instruction where the data is not wrong, stays minor.
- GEN-025's description now attributes its claim to the developer guide: whether the current Legacy client (3.8.0.2100) still leaves Odyssey out of LoadGame could not be confirmed.

## 31. Weak spots and a smooth confidence ramp (2026-10-17)

A review of the scoring maths (an outside opinion, checked against the code) raised two valid points. Its other points were already handled: the rules floor, structure weighting, missing layers, pairing with no pairs, and insufficient data. The two changes:

- **Weak spots.** The overall score is weighted by message count, so a broken low-volume event type barely moves it. For example, journal messages at 99 and 100 market messages at 20 still give 98.9. The grade stays as it is, since it measures what listeners receive per message. Instead, every event type with at least `low_below` (30) messages that scores below C is recorded as a weak spot, both in the card and in a new `scorecards.weak_spots` column (migration 0012), so the lists need not read whole cards. Weak spots show under the card's header, beside the grade on the All apps and New apps lists, and in the picker's version list. Existing cards were filled in once from their own rows: 77 of 989 have one.
- **Confidence ramp.** The low-confidence weight jumped from half to full at 30 messages. It is now `messages × min(1, messages / 30)`, a smooth ramp from 5 to 30 messages.

## 32. "Not seen in this version yet" (2026-10-17)

A card listed every event type the reference apps send but the version did not as "not sent by this version". For a new version with few messages, that read as if the app did not support event types its earlier versions sent; Outrider 2026.10.25 showed 16. Each card now records its event types with message counts in `scorecards.event_types` (migration 0013, filled once for existing cards from their rows). The card page splits the list when it is shown:

- **Not seen in this version yet:** an earlier version with messages on file sent it. The page shows the highest such version, linked, and when it was last seen.
- **Not sent by this application:** no version with messages on file has sent it. The "Not sent" tile counts only these, with the other count beside it.

Neither is scored. The reference column is now labelled "messages profiled", since it shows the profile sample (up to 2,000 newest per app), not messages on file. The card's Basis line now describes the confidence ramp (§31) correctly.

## 33. Wrong SystemAddresses the rules cannot see (2026-10-17)

A corrupted or stale SystemAddress was caught by GEN-030 (position outside the boxel the address encodes) and GEN-033 (a generated name that does not match it). Two cases got through:

- **Negative addresses.** Nothing decodes from them, so GEN-030 skipped them silently. New rule **GEN-036** (serious) flags any negative SystemAddress, in the message or a NavRoute hop. No upper limit is applied: none is documented, and the largest real id64 (7.3e15) is far from any boundary.
- **A wrong address in the same boxel, for a name that cannot confirm it** (hand-named systems, and hand-made sectors where GEN-033 returns None). Pairing now covers this. When a claim's address has no reference fact, it looks the system up by name *and* position (two systems can share a name, never a name and a position, so genuine duplicate names are never accused). If exactly one fact matches and its address differs, that is a system mismatch on `SystemAddress`. It is applied only where GEN-030 and GEN-033 are silent, so no fault is penalised twice. NavRoute hops are checked the same way. The lookup uses a new index, `facts_system_name_idx`.

This enforces the developer guide's MUST (Dev:444-456: cross-check the system name, StarPos and SystemAddress). A by-name search over all history beforehand (15.6M messages from other apps) found no bit-corrupted addresses. Of 824 addresses 1–2 bits off, 820 were stale locations (811 from Elite Warboard) and 3 were genuine duplicate names. All history was re-paired once so existing cards include the new check.

## 34. Recycled colonisation MarketIDs (2026-10-18)

Outrider 2026.10.24 showed station-pairing disagreements, all on MarketID 3958572546. The reference record (last seen Oct 11) was "Orbital Construction Site: Rahman Relay", a space construction depot in Col 285 Sector WD-M b22-4. Outrider reported it, correctly, on Oct 17–18 as the colonisation ship "Malaspina Depot" in Col 359 Sector RS-T d3-106. The game reuses colonisation's temporary-station IDs once a build finishes. In 30 days the reference apps themselves reported 2,332 space-depot IDs, 175 colonisation-ship IDs and 15 planetary-depot IDs in more than one system. A planetary depot's ID also appears to pass to the station built there.

Station pairing now skips a station when either the report or the record is temporary (`facts.temporary_station`): a space or planetary construction depot by type, or any ID in 3.95–4.0e9. That block holds only depots, colonisation ships (typed SurfaceStation) and untyped stations. Station records still update from newer reference reports as before. Station pairs already stored for these stations were cleared.

## 35. Stations judged as they were when reported (2026-10-18)

Outrider 2026.10.18 had a station disagreement on MarketID 128016640. It reported "Abraham Lincoln" (Orbis) on Oct 8. From Oct 15 18:04 UTC every reference app reports that ID as "Galileo" (Ocellus), from the game's own Docked events. Station records kept only the latest state and compared name and type against any record within 7 days of a report, before or after it, so a correct report from before a change was judged against the new state.

Each station record now also holds its previous name and type, when the previous state was last reported (`prev_seen_until`), and when the current one was first reported (`state_since`) (migration 0014). The fact upsert records a change when a newer reference report differs in name (ignoring case), or in type when neither type is the generic SurfaceStation. Types are stored normalised, so Ocellus and Bernal are one type, and an unknown type matches any type. Pairing compares a report against the state current at its time (`facts.station_state_at`): the previous state before the change, the current state after it. A report from between the two, or from an overlap, gets no name or type comparison. The 7-day freshness rule then applies to whichever state is used.

History was backfilled from the reference apps' Docked, docking and docked-Location reports, which come from the game. A previous state needs at least two reports, so one stray report cannot create a change. A first backfill grouped reports by name *and* type, so an unknown type or a carrier's FleetCarrier/SurfaceStation flip looked like a change, with overlaps lasting months that would have stopped checking about 22,000 stations. It was reset and redone: names are grouped on their own, and a type-only change needs a clean break (the old type's last report before the new type's first). The re-pair it had started was stopped, and all station pairs were cleared and re-paired.

Remaining limit: a report of a change no reference app has seen yet still disagrees with the record until one does. For busy stations that is minutes.

From a check of the EDDN archive: the 3.22–3.30e9 MarketIDs are original stations (June 2024 dockings at Coriolis, Outpost, Orbis and Ocellus stations there), not colony-built. Colony stations use 4.2e9+ (EDCD Discord, March 2025: depots and colonisation ships 395xxxxxxx, built stations 42xxxxxxxx, a planetary depot's station keeping its ID).

After the re-pair, 95% of the remaining station-name disagreements came from Journal Limpet. Its messages carried a June 10 docking but were received in July and September, so they were judged against the station as reference apps saw it months later. Station details are now judged at the message's own timestamp (the gateway's only when it has none). A replayed old journal entry is not a report of the station today, and its lateness is the behaviour layer's business. Construction sites are also recognised by name ("Planetary/Orbital Construction Site: …") for reports with no station type, such as ApproachSettlement. Mismatched station pairs were cleared and re-paired once more.

That left 3,412 station disagreements (0.23%). Two more patterns were ours, not the senders':

- EDDI reported MarketID 4353087235 in April–May as "Eesuola Dock" in Col 285 Sector TP-O d6-19. The record, last seen August 15, is "Ricardo Platform" in Shui Wei Sector JI-S b4-7. That colony-era ID went to a different station, which matches the EDCD Discord: static colony stations draw IDs from a shared pool. The system is now compared only when the report names the station on record (its current or previous name). A wrong system on the right station is still caught.
- About 830 Docked and docking reports from EDRobot and EDDI typed Coriolis, Orbis, Outpost and Dodec stations as SurfaceStation. SurfaceStation is the game's generic type, already ignored for change detection, so it gives no type verdict now either.

Then 707 (0.047%) remained, and three more patterns were ours:
- System names were compared with letter case ("delphi" against "Delphi"). They are now compared ignoring case.
- PowerPlay Stronghold Carriers are named in the player's language: a reference app recorded "Porte-vaisseaux de forteresse". Their names are not compared.
- Colony-era stations do change system. "Erebor" (MarketID 4274944003) was reported by the reference apps in HIP 7860 until 2026-09-09 and in Col 285 Sector RI-R c5-10 from 2026-09-28, so other apps' August reports were right. For MarketIDs from 4.2e9 up, the system is compared only against a record from within 7 days of the report. Original-galaxy stations, which never move, keep the any-age comparison.

## 36. Leads from the EDCD #eddn Discord (2026-10-18)

The whole #eddn channel (24,014 messages, 2016–2026) was read for anything bearing on the validator. 1,246 findings with authors, dates and message IDs are in docs/research/eddn-discord-findings.md (gitignored, private). Most confirm the design. These were checked against our data and acted on:

- **GEN-025 confirmed.** The maintainers' position (2022) is that a Legacy 3.8 LoadGame has no Odyssey key and the flag must be left out. EDMC and EDDiscovery still send `odyssey: false`, and today's maintainers tell Live from Legacy by gameversion. Rule kept, minor.
- **GEN-040 kept.** A 2026-07 statement that the gateway now strips repeated list items does not match the data. Repeats still reach the relay, in 13% of EDMC's outfitting/2, 88% of EDDLite's and 80% of EDDI's.
- **GEN-026 no longer applies to outfitting and shipyard.** There, `horizons` was defined as "the list holds Horizons-only items", from Outfitting.json and Shipyard.json (2019, 2021). One message on the current cards was affected.
- **Rescue ships (MarketID 3.4e9) are not paired on station details.** Frontier renumbers them at weekly maintenance.
- **EDDN's own outage is excluded from late and future-dated counts** (`eddn_outages`, 2026-06-30 07:00 to 2026-07-02 01:00 UTC, the move to Inara's Prague server). The late rate, normally about 7%, was 35–100% for those 42 hours: 587,000 of EDMC (Windows)'s 1.24 million messages, and all of EDAstro's. Weekly maintenance shows small late bursts too, but they are a few thousand messages, partly senders replaying journals while the game is down, and are left alone.
- **No change needed:** events the game itself writes twice (FSSAllBodiesFound about 16% and DockingDenied 2–5% at every reference app) are already absorbed, since behaviour counts only the excess over the reference apps. The community's personal-data key list is already rejected by EDDN's journal schema, so GEN-034 needs nothing more.

## 37. All-versions card (2026-10-19)

Apps that release often split their evidence: Outrider's versions hold 237 to 3,871 messages each, and score only 6 to 19 of its 22 event types, the rest being below the 5-message floor. Each app other than the reference apps, with two or more versions on file, now also gets an all-versions card. It scores every version on file together (version key `*`), so thin event types add up: Outrider's scores 20 of 22. The scorer's queries filter `software_version = ANY(...)`, with one version for a version card and every version on file for this one. All-versions cards have their own worker job and refresh once a day (below), and are dropped when an app falls to one version on file. Reference apps don't get one, since their own cards cover only 7 days.

The version card's header shows a compact "All versions" line (versions, since when, grade and score, messages, event types, weak spots) linking to the combined card. The Versions table lists it first. The current version stays the headline: it says how the app behaves now, while the combined card says how it has behaved overall, and a problem fixed in a later version keeps counting there until those messages age out.

The New and All Applications lists link to the all-versions card where an app has one, and show that card's grade and score, so the grade on the list matches the card it opens. The newest graded version's grade appears beside it ("all versions · current 2026.10.26: A 100.0"), so a regression or an improvement in the current version is still visible. Apps with one version, and the reference apps, are unchanged. The rebuild job (`followups.rebuild_other_cards`) also rebuilds the all-versions cards, after the version cards.

All-versions cards first ran in the scorer's shared 10-minute run, after the version cards. Active apps' version cards are almost always due again, so the runs hit their budget first: by 2026-10-24 no all-versions card had been refreshed in 6 hours, and 51 of 61 were over 12 hours old. They now have their own worker job (`all_versions`, every 30 minutes, its own 10-minute budget) and refresh once a day (`all_versions_refresh_hours: 24`). Every version on file changes slowly, so new messages alone don't make one due.

## 38. Outrider page: finished days stored nightly (2026-10-21)

The private Outrider page estimated other commanders for every day it showed. Finished days were cached in memory for an hour, so the first load after a restart or expiry took about 12 seconds. A worker job (`outrider_days`, checked hourly) now stores each finished day's other-player messages and commander estimate in `outrider_days` (migration 0015), once a night after 3 AM New York time. It redoes the last 7 days each night, because messages arrive late (apps sending old journals, EDDN catching up after an outage) and mark-mine judges new ones every 10 minutes. It also fills any day not stored yet. The page reads finished days from the table and works out only today, so a cold load takes about 0.5 s. The live per-day message counts are a cheap query and stay live. A day missing from the table falls back to the old live calculation.

## 39. Bad data found (2026-12-04)

A service that stores EDDN data reported faults that an A-grade card did not show. Our data confirmed them: SrvSurvey-XP had sent 169 live-game messages with wrong `horizons`/`odyssey` flags, and 17 with a 2024 game version. Two things hid them: no rule covered either fault, and the rules layer reads only the newest 5,000 messages per event type and weighs failures by how common they are, so a few hundred bad messages in 109,000 could never show. A listener still has to undo each one.

**New rules**
- **GEN-028** (serious): `horizons: false` on live, journal-sourced data. Every live LoadGame has Horizons true. `odyssey: false` with `horizons: true` is normal (no Odyssey) and passes. Same exceptions as GEN-026, which keeps the pair with `odyssey: true`, so nothing is counted twice. In two days the reference apps sent no such message in about 1.6 million. On seven days from June to November, EDDiscovery, EDDLite and EDO Materials Helper sent 130 in about 2.3 million journal messages.
- **GEN-029** (serious): a gameversion that a compulsory update had replaced more than a day before the event. `rules.LIVE_RELEASES` lists when each version went out, from the reference apps' own messages. Since 2026-12-10 new releases are added automatically (§40). The only reference-app hits are from "EDMC 5.13.1", a steady stream of market messages tagged 4.1.2.100; it is not a current reference version.
- **GEN-029B** (serious): the reverse, an old event tagged with a version that came out more than a day after it. Mostly leftover Market.json, Outfitting.json or Shipyard.json files sent under the running game's version. Also uses `LIVE_RELEASES`. EDMC sent 313 in 30 days, so it also counts on reference apps' cards.
- **GEN-024** (note): an event more than 30 days old, replayed. Allowed, and some services do it by design (EDAstro), so it is only a note; the lateness itself still counts in the behaviour layer.

SrvSurvey-XP's 17 messages were one route re-sent: while replaying a 2024 journal it read the current NavRoute.json for each old NavRoute event and sent it with the old journal's version.

**The list.** Rules with a `bad_data` label in `rules.yaml` are the ones whose failure puts wrong data into a listener's database. The worker's `bad_data` job (every 10 minutes) checks every message from the other apps once, in id order, and keeps daily counts with an example in `bad_data` (migration 0016). /test schemas are skipped, and it pauses during both archive-import passes (pairing only during the first). The card lists them with pairing's disagreements, which already cover every message, and the header links to the list beside the grade. Notes are listed but do not raise the flag. Nothing here is scored again: the rules and pairing layers already do that.

After changing a labelled rule, run `scan-bad-data --restart` to count history again, then `rebuild-cards`.

## 40. Game releases and betas found automatically (2026-12-10)

GEN-029 and GEN-029B need to know when each live game version went out, and GEN-014B and GEN-029B which client builds were betas. Both were hand-kept lists in `rules.py` (`LIVE_RELEASES`, `BETA_BUILDS`), with a line added after each update. Until someone added it, GEN-029 missed the new version, and a beta was missed altogether. The Law and Disorder beta (4.5.0.0, build r337208/r0, 2026-12-04 to 12-09) said plain "4.5.0.0", and about 4,000 of its messages went to live schemas before anyone noticed.

**How.** The worker's `game_versions` job (`releases.py`, hourly) keeps `game_version_hours` (migration 0017): per complete hour, the live-schema messages each reference app group sent per gameversion and gamebuild. Only events sent within the hour they happened count, so a replayed journal does not look like a running client. It takes about 3 seconds a day. The first run counts the last 190 days. From those hours, `decide()` finds:

- **a release:** a version newer than the current live one becomes live in the first hour it carries at least half of the reference traffic, from 200 or more messages and at least two reference app groups. It went out in the earliest hour of the day before in which it had a tenth of the traffic and 20 or more messages. Updates are compulsory, so a release takes over within an hour or two of the servers coming back;
- **a beta:** a build of a version newer than the live one, seen in at least 6 hours while staying under a tenth of the reference traffic. A build that later becomes the live one is not a beta: Frontier reused 4.4.0.0's beta build id for the release. A running beta is therefore known within about 6 hours, before its release.

The results go into `game_releases`. Before each worker job, and before `scan-bad-data`, `rebuild-cards`, `scorecard` and `rules-report`, `releases.apply()` merges them into the rules' lists. The hand-kept lists stay as the verified history, and a version they already have keeps its date.

**Counting again.** The bad-data scan reads each message once, so messages checked before a release or beta was known were checked against the old lists. When the job stores something new, `bad_data.recount()` counts only the rules involved again, from the day it starts up to the scan's watermark, in one transaction: GEN-029 and GEN-029B from a release's first hour, and GEN-014B and GEN-029B from a beta's first hour.

**Checked against history.** Run over June to December 2026 with only the first hand-kept line given, it found every hand-kept release with the same build. Five match the hand-kept hour, and three are one hour earlier (the hour with a tenth of the traffic). It found all three betas in that period (4.4.0.0 r329880, 4.4.1.0 r332668, 4.5.0.0 r337208) and nothing else. It also found 4.4.0.0 (r330116/r0) live from 2026-06-30 17:00 UTC, which the hand-kept list lacked. That line is now added.
