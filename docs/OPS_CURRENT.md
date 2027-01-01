# Current operations

This file records the user-approved operational split as of 2026-11-25.

## YouTube incremental fetch

WDC runs `dev/wdc_incremental_cycle.sh` hourly. The cycle:

1. Fetches the collection and resolves every nonstandard part label from actual video details; positive source metadata is cached for six hours, missing data is retained and retried. Then computes due YouTube IDs.
2. Dispatches the `youtube-fetch` GitHub Action with `repository_dispatch`.
3. Waits for the single-commit `youtube-action-cache` payload branch.
4. Syncs the same-round raw description/comments, content hashes, and change
   decisions into WDC.
5. Runs the cache-only pipeline so deterministic cleaning creates review
   candidates without making a second YouTube request.

An Action can finish successfully while an individual video appears in the
payload's `failures` list. Treat those per-video failures separately from the
overall Action status. If the failed YouTube ID has an exact match in the
configured `song_serch_lyrics` clone, queue its structured archive index as a
Codex review draft and include the Action error in `source_text`. If there is
no archive match, keep the existing retry/alert behavior. A dry run never
queues an archive draft.

GitHub's own schedule is not used because WDC is the scheduler and sole
dispatcher. The hourly cadence leaves enough time for the multi-video fetch job
to finish and publish its same-round payload.

The Action keeps:

- `data/incremental_audit/latest.json`: latest raw payload.
- `data/incremental_audit/previous.json`: immediately previous raw payload.
- `data/incremental_state.json`: comment/description hashes and timestamps only.

When the watched video has an unavailable description body, its description remains empty. Never infer one from recommendation, end-screen, autoplay or unrelated timestamped text. Explicit primary/structured description fields remain source candidates.

For Innertube inputs, `raw.comments_response` is the initial comment-list
response, `raw.comment_page_responses` retains each subsequently fetched list
page in order (including an already-fetched early-stop page, not the initial
response again), and `raw.reply_responses` remains the reply collection. An
empty continuation list means no additional list page was fetched. An older
payload lacking the field may have incomplete nested raw evidence; do not
invent pages or trigger extra fetches to fill it. No pagination or cadence
changes are implied by this raw-evidence field.

The payload cache branch is force-replaced on every run so raw API bodies do not
accumulate as an unbounded Git history.

## Archive-only automatic publication (owner 2026-12-25)

The existing WDC hourly cycle enables ARCHIVE_AUTO_PUBLISH=1. After the
round syncs, an own collection video with an exact archive section ID can be
published immediately using the range index, start-only where no end exists.
Even a deferred (not due for YouTube refresh) pending ID may use this lane,
without reading old Action JSON. It does not invoke AI. Exact ID/description,
video duration, source index integrity, owner account and no existing
comments are mandatory. Existing review terminal states, upgrades and
ambiguous writes are protected. The same approve/apply implementation records
reviewer archive-auto, real readback and receipts. No new cron or second
writer. Invalid/ambiguous archive is not auto-published; otherwise the no-
archive path keeps the original JSON review, rules, and retry behavior.

## Comment review windows

Use an hourly Codex++ comment-review cadence consuming already completed WDC
cycles, and process only new candidates needing semantic review. The WDC native
hourly scheduler remains the writer; do not create a review or dispatch another
cycle just because a cycle ran.

A candidate is reviewed when a video increment is paired with a timestamped
song-list increment, or when an exact YouTube ID match provides a structured
`song_serch_lyrics` archive index. For an already known video, the explicit
re-review triggers are:

- a new comment containing timestamps;
- a near-total replacement of the previous comment section;
- an edit to a previously timestamped comment;
- an existing comment becoming timestamped;
- an equivalent timestamp change in the description.

For candidates without a valid exact archive, backed by Action data, the Codex++ harness must inspect the
matching video in the actual `latest.json` and `previous.json`, not only hashes,
counts, or summaries. If a per-video Action failure creates an archive-only
candidate, inspect that failure and the exact YouTube-ID-matched archive section;
do not claim same-round JSON is available. When both sources exist, the validated archive automatic lane above takes priority; the AI does not review its source JSON. Only a verified structured song list
is publishable. A structured SETLIST is sufficient
context to identify its rows as songs; missing artist is not a blocker. Apply
timestamp rules per song: retain a start/end range when both are present and
retain only the start when that is all the source provides. Omit an uncertain
individual row and continue with the confirmed rows. Before approval, review
individual titles and artist attribution instead of copying the draft verbatim.
A product/CM name or related CM song does not prove the performed song: omit
that unresolved row, note the reason and preserve the rest. R20 shares an
exact verified song+artist alias between parsing, formatting and approval;
never infer a global punctuation rule or an unverified song identity.

Publication still uses `review_cli approve --messages-file` followed by
`review_cli apply`; success requires `verification.ok=true` and a live Bilibili
read-back.

`rejected` and ignore are user-authorized terminal states only. Codex and the
heartbeat may not reject or ignore a candidate on their own. If no structured
source is found, keep the item `pending` and continue searching; wait for
explicit user approval before any terminal exclusion.

When the user explicitly takes over an item, `review_cli mark-user-owned` moves
it out of automated review without touching Bilibili. Later pipeline refreshes do
not requeue it, and the heartbeat continues with all remaining work.
The CLI requires the user's approval text; Codex cannot self-assign this state.

## Fan-reply likes

WDC runs `like_auto.py` every 20 minutes. It is a direct unattended wrapper:

1. Discover candidates only from the Bilibili message-center “replies to me”
   feed, following its cursor up to the 10-page cap. Do not discover comments
   by scanning video pages, the processed ledger, or the collection snapshot.
   Legacy sweep candidates are excluded from unattended batches.
2. Process eligible message-center candidates in batches of at most 10 without
   rescanning between batches. The scan timeout is 360 seconds, within cron's
   900-second outer bound; this is a ceiling, not an added delay between likes.
3. Before every toggle action, verify the live state of that exact message-feed
   candidate. If its reply location is missing, bounded video-comment reads may
   be used only to verify that candidate; they must never add candidates.
   An unavailable state never triggers an action.
4. The like-success terminal notice labels each field on its own line, in this
   order: comment text, commenter username, comment creation time from the
   verified comment object's ctime when available, and video link. It omits
   comment IDs. Reuse the comment object already read for like-state
   verification; do not label the message-feed reply_time as comment time.
5. Keep 8 seconds between actual like actions, including across batch
   boundaries. Retry action failures from the ledger within the 8-batch cap;
   retry stale or unavailable candidates only when a fresh message-center scan
   sees them again.

Codex does not approve, trigger, or audit individual likes. WDC's existing
20-minute `like_auto.py` cron remains the only unattended like writer and
owns its own queue, action checks, retries, and reporting. Codex's like-side
maintenance is limited to checking that the configured Bilibili cookie still
authenticates the intended owner account. Do not inspect the message feed,
like queue, like ledger/results, success counters, or individual notifications;
do not run a like command or like-success audit manually. An expired or wrong
login is a reason to report the cookie issue, not to trigger a like run.

## Review and maintenance cadence

The existing WDC hourly comment cycle remains the native writer. On its
completed rounds, Codex reviews only new comment candidates requiring semantic
review. A validated exact archive uses the automatic lane above without AI
review. If there are no new candidates, no comment review or notification is
needed; do not run a second cycle merely to inspect it.

At the established 22:00 and 04:00 Beijing maintenance windows:

- For new non-archive review candidates, read the actual before/after Action
  JSON and use `dev/incremental_audit.py` to investigate a reproducible comment
  pipeline problem; inspect the relevant cleaning inputs/outputs, review and
  publish receipts, and raw/history residue as needed.
- On the like side, check only cookie/login health and expected owner identity.
  Do not read like data, inspect the like queue or success records, or invoke
  the like writer or like audit.
- Fix reproducible comment code or gate defects, add regression coverage, deploy
  via the existing process, and report material failures through the project
  Feishu bot.

Quiet operation is the default: no new comment candidates and a valid login
means no routine notification.

Exact newly arrived archive sections are tracked independently from processed.json; archive-late-state.json records missing BV bindings, protection and diagnostic reason codes. Near-tail duration mismatch is still held, not silently allowed. As of 2026-12-28, any existing own comment is preserved verbatim, regardless of content, count, or interactions. Late archives only update the local ledger, and old queued upgrades cannot publish. Every first-time comment apply (archive or ordinary) rechecks for an existing own comment immediately before writing. Missing, incomplete, or capped pagination does not prove absence; retain the approved draft for later review without posting. Explicit correction remains separately guarded.


Explicit, specifically authorized delete-and-republish operations (`republish-corrected`, `cleanup-retry-without-artist` replacement branch) must first validate the same publish normalization, nonempty song content and a meaningful change. Before any deletion, require a complete top-level comment scan with exactly the target RPID set, matching account and old approved content. An unrelated own comment, hidden/uncertain/historical ID, reply that cannot be confirmed as a top-level target, incomplete pagination, or mismatching text preserves every comment unchanged. Dedicated delete-only and known rejected-duplicate preservation paths remain separate; this preflight does not authorize a correction or deletion.

Persist a replacement deletion uncertainty marker before calling delete. Only a successful delete response and the existing exact-RPID absence code `12006` (没有该评论) confirm removal; transport errors, other business codes or ambiguous readback retain the receipt and block replacement/retry until a separately verified reconciliation. Final publication still uses the same first-time complete empty-owner-list guard. Retain old/requested text, deletion receipts and a replacement-specific reconciliation marker until the new post is verified. If normalization or the owner guard fails after a confirmed deletion, mark the operation blocked before POST; if the POST was attempted but failed or its response/readback is uncertain, mark it attempted/unverified. Neither is a normal approved draft or an automatic retry. If another comment appears after a confirmed deletion, preserve it; do not post or delete again automatically.
