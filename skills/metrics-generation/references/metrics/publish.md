# Publish within the selected task scope

For an explanation only, give one short paragraph on scope, approval, release and readbacks.
Do not run tools or request approval again. When a checked plan is ready and approval is
the next step of a requested save, show the preview and ask once as below.

Start only after the person chooses an Atlan save or move. A local preview or draft needs
no Atlan call. For an explicit pre-dispatch helper refusal, explain what stopped and the
next action. A denied permission or a cancelled save ends the attempt.

Use the person's Atlan Trident connection for every registry write. For a file upload,
use the address that connection returns. Publish only what
`plan.json` marks `ok`. The checker enforces `publication-holds.json` for engine exports.
Preserve the hold manifest and source receipt; never reintroduce held bodies or links, infer
status from prose, or delete evidence to make a plan pass. Repair through the engine gates
and export a new context. A held-only export stops with its reasons and sends no write.

## Contents

- Contract preflight
- One connection, from inventory to readback
- 1. Preview
- 2. Metrics
- 3. Saved queries
- 4. Links
- 5. Verify
- 6. Move to another workspace

## Contract preflight

Follow the [publication contract](../../modules/metrics/contracts/README.md) for every
input route, including local files and demos through the same engine. Read
`registry__get_kind_schema` once per kind in this publication session and compare its
`properties.definition` with the checked-in metric and saved-query schemas. Reuse those
schema reads throughout the session. Hold affected writes on a mismatch and report the field;
never send an unsupported shape or bypass validation. Run `CONTEXT check` again on the exact
bodies after any repair. Keep the existing publication authorization and transport.

## One connection, from inventory to readback

A host can hold more than one Atlan connection (a plugin's own server, a claude.ai connector,
a second environment), each signed in to its own organization with its own personal
workspace. Read the live inventory, approve the plan and send every write through the same
connection. Follow [connect to Atlan Trident](../../../ask/references/connect.md) to sign in, and [choose the workspace](../../../ask/references/workspace.md).
Record the selected `workspace_id` and the returned `personal_workspace_id` in the context's
`inventory.json`. If the connection changes, refresh that inventory and show the plan again.

## 1. Preview

Before previewing the plan, follow [existing-work reconciliation](reconciliation.md). Read
its review requests and preserve coverage limitations in the handoff, including when the
final plan reuses every artifact. A reusable total does not imply every proposed cut is covered.

For setup runs, show the completed-collection review from
[the presentation flow](../../../build/references/setup/presentation.md) if it has not been displayed. A file link, tool result or counts alone
does not count. This also applies when every artifact is being reused; no extra approval
is required for read-only reuse. Show changed definitions again after reconciliation.

Review the plan from `plan.json`. Keep the detailed bodies and link list in the private
preview file. Put one short summary in the approval question. Combine counts on a line.
Name only applicable changes. Omit internal checks, file names and missing optional details.
Keep a simple plan under 80 words. In chat the last line includes both choices. Don't
repeat them in a second list. Adapt this short question:

> Your report produced 4 new metrics, 5 saved queries and 5 source links. No revisions.
> All 9 passed. Revenue totals settled orders.
> Members of Sales in Example Org can see definitions, questions and SQL, not your data.
> Changes release automatically. I'll read back each save to verify it.
> Save this plan to Sales or keep it on this machine?

Adapt these details to the actual plan:
- "Ready to save to <workspace>: <N> new metrics, <N> updated and <N> already there, plus <N>
  saved queries."
- For moves only, say which originals would be archived after copying.
- "For example, <metric>: <definition in plain words>."
- "<N> were tested on your data. <N> weren't tested."
- for every held item: "Held back: <name>, because <reason>." After the last one: "To fix one,
  tell me here and I'll rebuild it."
- for every revision of a live metric or saved query: "Updates <name>: changes <fields>."

Fill every count as it reads: "1 new metric", "1 saved query", "1 was tested".

Use the project conventions' authorization record. Check it with the shared
`scripts/analytics_flow.py --authorization <project>/authorization.json --context <context-dir>
--workspace <workspace-id> --source <original-asset-identity>` helper. Repeat `--source` for
multiple selected assets. It reads the checked plan and all three body files, counts revisions
from checked actions and returns a plan ID bound to those exact bodies, source identities and
target. Record that ID only when the user approves this concrete plan. The helper returns:

- `continue`: the user approved this exact plan. State the counts and target ("Saving <N>
  metrics and <N> saved queries to <workspace>."), then write.
- `deferred`: the person requested drafts or a preview. Save the preview and stop.
- `needs_context`: resolve the named missing target, changed scope or unauthorized revision
  once, then record the decision.
- `needs_confirmation`: in the question itself include the preview above, the helper's
  `disclosure`, the organization and workspace, who can see the contents, the number of
  links and whether changes release automatically or stay pending. Use verified information
  only. If access or release details are unknown, say so. Name the selected source.
  End with a single approval question and no other prompts.
  Offer **Save this plan** and **Keep it on this machine**. Wait for an explicit yes to this
  plan before recording its ID in `approved_plans` and rerunning the helper. A request to
  publish, a workspace choice or automatic mode alone never approves a plan.

Apply this in guided flows too. A refusal keeps drafts local. With no answer, stop before
writing. If the connection, audience, release action or archive list changes, obtain fresh
approval even if the plan ID is unchanged. Approval covers no agent registration, score or
proposal. Read-only reuse needs no write approval. Creating links or archiving originals
always needs plan approval, even when every destination artifact already exists.

A checked plan is not authorization by itself. The source and workspace must match the trusted
conversation record. If the person drops items, rerun `CONTEXT check` and keep the new plan within
that scope. Use the checked bodies, ETags and release readbacks below. Never ask again for file reads, or because the publication phase started.

**Show me 5 first** has an immediate action: run
`python3 "<build-dir>/scripts/project.py" --run-dir "<run-dir>" preview --limit 5 --format markdown`
and display its returned text in this response. Use `--kind sql_query` for saved queries.
If fewer than five exist, show all; if zero, show the reason. Do not publish, restart extraction
or ask for a workspace to show samples. Optional rich cards must fall back to this text.
**Show all** uses `--all`. **Keep it on this machine** preserves the run with an unshared status.


## 2. Metrics

### Save the checked batches

Run the local batch helper with the reviewed context, authorization, workspace and
one `--source` per selected asset:

```sh
python3 "<build-dir>/scripts/publication_batches.py" --context "<context-dir>" --authorization "<project>/authorization.json" --workspace "<workspace-id>" --source "<original-asset-identity>"
```

It gives you a manifest in the run and batch files with the checked definitions.
Send its `preflight` read through the connection that will write. A refused or empty
reply means that connection cannot reach the workspace. Stop there. Its counts are
the "before" side of the count check in **5. Verify**.

Below, `FOLLOWUP` means
`python3 "<build-dir>/scripts/publication_followup.py" --run-dir "<run-dir>" --workspace "<workspace-id>" --manifest "<manifest>"`.
For a file upload, use `TRIDENT` for `python3 "<ask-dir>/scripts/trident.py"`.
Run each command as written, the whole command in the call itself, never kept in a shell variable.

1. Run `FOLLOWUP status`. Use `unsent_batches` in order. Run `FOLLOWUP file <index>`.
   Run `TRIDENT prepare <file> <workspace-id>` with its file and workspace. Confirm
   the returned `request.sha256` matches the file step's `sha256`. Call
   `registry__request_file_upload` with exactly the printed `request`, then
   `TRIDENT send <upload> <token_upload_url>` with the returned address. Use the
   original `upload_key` only after the upload succeeds. It works for 15 minutes.
2. Run `FOLLOWUP claim <index> --upload-key <upload_key>`. This reserves the batch and
   returns `registry__create_artifacts` with its kind and `items_upload_key`.
   With no shell or no `curl`, use the host's local Python runner for
   `FOLLOWUP claim <index> --inline` and pass its exact `items` instead. For a host
   with a smaller call limit, set `--max-bytes` when first preparing the batches.
   Never truncate a definition or type an item. If the host cannot run the local
   helper at all, keep the checked plan for a host that can record the dispatch.
3. Send the reserved descriptor once with the current connection's write runner and
   session. Keep its `select` when the tool offers it. Record the reply as returned
   with `FOLLOWUP capture --batch <index> --input <reply.json>`, or pass its JSON on
   stdin and omit `--input`. This records each item's name and id or refusal.
   For several replies, use `FOLLOWUP advance --input <file>` with
   `{"results":[{"batch":0,"reply":...},{"request":...,"reply":...}]}`.
   A missing or incomplete reply leaves unknown outcomes. Totals alone do not
   identify which items were saved.
4. Report the saved, refused and unknown outcomes by name, with the reason for each
   refused or unknown item. When Trident refuses everything with "You do not have
   permission to perform this action", say: "Atlan refused to save it in <workspace>,
   so nothing was written, and your rule is still kept here. Either the Metric app isn't
   installed in your Atlan organization, which can be so even when your plan includes
   it, or your role can't add metrics to that workspace. An admin can check both, and
   can install Metric from the Store in Atlan. Then I can save it." In their personal
   workspace the first is more likely. Don't try again, and don't suggest another
   workspace. If they name one themselves, try it once with its own approved plan.
   If only some items were refused, say which ones and use the same explanation
   for those items. When the person or host denies a call, stop and keep the drafts.
5. On a lost or incomplete reply, run the helper's `lookup_batches` before sending
   anything else. Record the actual reads with `FOLLOWUP capture`, using
   `{"request":...,"reply":...}` and the descriptor without the runner session fields.
   Check the workspace, source identity and full definition with a readback. A
   same-name artifact with a different identity is a conflict. Never replay a
   reserved batch, even in a new conversation. Only an item confirmed absent can
   be considered in a newly checked and approved plan. When resuming, open the
   same local run and manifest and start with `FOLLOWUP status`.
6. Send `verification_batches` and capture the replies. If a batch read is cut, use
   the single descriptors. When a latest release is missing or differs, send
   `head_readback_batches` to verify what was saved and read its `is_released`.
   A create response proves a save but does not prove release. Follow the link
   procedure below using only confirmed endpoints. After an uncertain link write,
   read the existing links again before doing any further link work.
   Run `FOLLOWUP status --finalize` when the helper shows `ready` or `partial`.
   It records the verified results locally and performs no Trident writes.

- **Revise:** append a new version to the matched artifact (`match_id`), as
  [appending a revision](#appending-a-revision) below says. Keep its `name` and `display_name`.
  The checked body already carries `definition.version` one above the reviewed live version.
  Do not change it after plan approval. Record the readback with `FOLLOWUP capture`.
- **Reuse:** nothing to write. Record the live id.
- A `409` on create means the name is taken. Report it and hold the item: "<name> wasn't
  saved, because <workspace> already has one with that name. I held it back rather than rename
  it." Never rename to get around it. When `registry__list_artifacts` shows none with that name, an archived one still holds it. Say that
  instead: someone who looks after <workspace> can bring it back in Atlan.

Never rename. Archive only to finish a requested move ([6. Move](#6-move-to-another-workspace)).

### Appending a revision

The one procedure for every new version of a metric or saved query, here and in an improve
round. Definitions are immutable within a revision, and `registry__patch_artifact` cannot edit
either one. Read the current head with `registry__get_artifact` (no release selector) and keep
its `etag`, then call `registry__append_artifact_version` with:

- `artifact_id`: the existing metric or saved-query ID;
- `if_match`: the exact head ETag reviewed;
- `metadata`: the complete `definition` from `metrics.json` or `queries.json`, as this version's `CONTEXT check` left it (it takes rows of data out), preserved `source_version` and `source_metadata`, and
  `auto_release` as the caller says (an improve round sends `false`); omit line fields such as
  `name` and `workspace_id`;
- `idempotency_key`: one unique key for this reviewed change, reused with identical arguments
  only to recover an uncertain write.

Do not copy server-owned hashes or validation receipts. Confirm the head still matches the
reviewed base before appending. A metric's positive-integer `definition.version` must never
decrease; execution-input changes require a higher value. A usage-note-only query change needs
no metric semantic version. Read back the same artifact ID and new ordinal. A stale token
refuses the write: re-read and reconcile instead of blindly retrying.

## 3. Saved queries

The same three actions, with kind `sql_query`.

Writes follow the workspace's release policy for each channel:
- under `auto`, each new revision is published;
- under `manual`, it stays unreleased;
- a deliberate draft can send `auto_release: false` where the policy permits.

Read `is_released` for each saved item. A producer's `verified` claim does not decide publication. Untouched queries get no backfilled
releases. Record the actual release id, channel and version id of each published query, and
never assume a create published.

For a write that stays unreleased, publication happens on the metric's page in Atlan, or through an
authenticated Atlan Trident release client when publication is authorized. Discover that capability
and never invent an MCP release tool. If none exists, leave publication pending and say "They're
saved in Atlan Trident but not yet released, so your agent can't answer from them yet."

## 4. Links

Only after both ends exist, and only the approved list:
1. Resolve each end to its artifact id from `published.json` or the plan's `match_id`. Confirm
   both are in the workspace. Hold any link whose end is missing or ambiguous, and never guess
   by name. Metrics and saved queries can have the same name: index endpoints by kind and
   source identity (or kind and name within the reviewed workspace), never by name alone.
2. Read `registry__get_kind_schema` for each source kind, and write only the relation types and
   target kinds it declares.
3. **`depends_on` is the metric app's to write**, from each metric's `definition.depends_on`,
   after the metric is written. Never create one with `registry__relate_artifact`: an edge you
   write first carries no `derived_from` marker, so the app never removes it when the
   definition later drops that input. Read each metric's edges with
   `registry__get_related_artifacts`. For a `depends_on` in the approved list that is missing,
   call `extension__metric__resync_lineage` (with `metric_id`) once and read again; if it is
   still missing, hold it and report it. Once the derived edge exists, restate it as a link in
   step 4's `registry__relate_artifacts` call, passing only `attributes` (`why`, `relation`,
   `role`, `confidence`): the gateway merges them into the derived edge and keeps its marker.
4. For `source_of` and `uses_metric`, the saved query is the `artifact_id`. Read its existing
   links first. A link that matches on source id, target id and `rel_type` is reused unchanged;
   one whose metadata conflicts is held for review. Write every missing link, with the
   restated `depends_on` edges, in one `registry__relate_artifacts` call (up to 100 `links` a
   call), each passing `artifact_id`, `subject_id`, `rel_type`, and its `attributes` (`why`,
   `confidence`). Its result has one slot per link in order; resend only the failed links once
   their cause is fixed. Never send one `registry__relate_artifact` call per link.
5. Read each one back, and record which links were created, reused, restated and held.

Never derive links from other workspace artifacts, and never write workspace-wide.

## 5. Verify

Count by kind in one call: `registry__get_artifact_counts` with the `workspace_id` and
`group_by` `kind` (on a gateway without it, `registry__list_artifacts` with `limit` 1 per kind
and read `page.total`). Each kind's count should equal its preflight count plus confirmed creates. Resolve a
difference by name in the workspace before doing any further write. Then `registry__search_artifacts` for one sample
question with kind `sql_query`. It should come back near the top. Report the counts at the
workflow's STOP gate.

## 6. Move to another workspace

`registry__move_artifact` refuses metrics and saved queries: their links must stay in one
workspace. When the person asks to move saved ones, copy them and archive each original in the
same run once its copy is in place. Never leave an original live for a later cleanup when its
copy is ready.

1. Before any write, read `registry__list_workspaces` on this connection. When the old
   workspace shows `can_manage: false`, archiving will be refused: name who can and stop.
2. Read each original's head with `registry__get_artifact` and its links with
   `registry__get_related_artifacts`. Hold an original whose head no longer matches its checked
   body, that any artifact outside the moved set links to or loads, or that links to a metric
   or saved query outside it. A held original stays in the old workspace, so repeat these
   checks until none more is held: also hold every original a held one links to or loads, and
   every original that links to a held one. Name each held original with the reason.
3. Run this flow again from **1. Preview** for the target workspace, through the same
   connection, for the originals not held. The preview adds every original to archive, by id:
   "Once each copy is in place, I'll archive its original in <old workspace>: <name> (<id>)."
   Leave out the line about choosing the workspace now: the archive list takes its place. One
   approval covers the copies and that list.
4. Create, link and verify in the target as above.
5. Archive saved queries first, then metrics, each metric before any metric it depends on, so
   stopping at any point leaves no live original linked to an archived one. Just before each
   archive, read the original again as in step 2 and hold it if its head changed or it gained a
   link from outside the set. Archive an original with `registry__archive_artifact` (run with
   `mcp__call_tool`) only when it is on the approved list, its copy was created or reused, the
   copy's release reads back, and every approved link of the copy exists. Under the `manual`
   release policy the copy has no release yet: keep the original live and say "<name> stays in
   <old workspace> until its copy is released in <workspace>." If an archive is refused or its
   confirmation declined, stop archiving and keep the rest live. When the person later says the
   copies are released, read their releases back and run this step again against the same
   approved list.
6. Report the new ids, the archived originals, and every original still live with its reason.
