# Use what was built here

Run `ASK definitions find "<measure>"` from the project folder before asking for a source the build already uses.
It reads builds kept here or saved to Atlan Trident, including runs kept by the earlier plugin.
Look at what each result counts. Choose the newest matching build whose check passed, before one that has not run, and name it in the answer.
When a kept rule and a built definition, or two builds, measure the same thing with different rules, explain the
difference and ask which counts. If a matching definition was held back or failed, say why.
Ask before using another rule for that measure. A correction needs a fresh check before it can answer.

For `not run`, run `next.argv` with `next.input` as JSON on stdin. On a warehouse, run the returned statement
through the recorded tool and send its result back as directed. Search again. If the check passed, answer from
the definition and say you tested it just now. If it still cannot answer, say why.

For a passing definition, run the exact `next.argv` command with `next.input` as JSON on stdin. Supply any named parameter values separately in `parameters`. For a changed window or breakdown, keep the formula, joins, grain and mandatory filters.
Use the same run's read-only `PROJECT execute -` locally or `PROJECT warehouse-sql -` for the warehouse.
Use the connection that checked the build. A warehouse plan needs a fresh result through the recorded tool.

Apply Ask's answer checks and use its usual card and text. Use `saved` as the card's rule source.
Under **Based on**, say "<metric or saved query>, built here in <build name>."
When the person asks for the team's released definition, use [released retrieval](../../build/references/retrieval.md#released-answers).
Do not append the build's ready question or offer to keep the rule again.

## When asked

- **Make a dashboard from these answers.** Follow [the build's dashboard guide](../../build/references/dashboard.md) with the definitions and results used.
- **Fix this built metric.** Use [Edit](../../metrics-generation/SKILL.md) to change its rule, check it again, and answer from the corrected definition once the check passes.
- **Fix a Trident metric someone else owns.** Follow [Propose](../../metrics-generation/references/propose.md). Nothing changes until its owners accept it.
- **Move a whole dashboard.** Offer to build its metrics: load `build` with that dashboard after a yes. It tests each one, and compares it with the
  dashboard's own formula.
