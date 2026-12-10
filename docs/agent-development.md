# Agent-assisted development

[AGENTS.md](../AGENTS.md) is the single repository-wide source of shared agent rules.
Agents are optional development tools; no application feature needs an LLM.
Use [CONTRIBUTING.md](../CONTRIBUTING.md) for setup and
[development.md](development.md) for verification procedures.

## Official discovery

Codex discovers instructions when a session starts. At each directory from the
project root to its current working directory it selects at most one file:
`AGENTS.override.md` first, otherwise `AGENTS.md`, then configured fallback names.
Global guidance may also apply. A same-directory override replaces the shared file
in discovery; it does not automatically include it. This repository needs no global
configuration changes or custom fallback filenames.

Start a new local session with this repository as its project/current directory.
Changing into it during an existing chat does not prove startup discovery occurred.
After changing instructions, use a fresh session to verify discovery. See
[official AGENTS.md discovery](https://developers.openai.com/codex/guides/agents-md).

## Optional private owner guidance

`AGENTS.override.md` is ignored at every directory depth and explicitly denied by
the publication guard. Before creating one in another checkout, verify its ignore
rule first; an ordinary clone does not contain another owner's private guidance.

```bash
git check-ignore -v -- AGENTS.override.md
git ls-files -- AGENTS.override.md
```

The first command must identify the repository ignore rule; the second must print
nothing. An ignored path already tracked in Git is not protected by `.gitignore`.
Never force-add an override. Begin its content with this exact line:

```text
Before working, explicitly read ./AGENTS.md.
```

Keep personal conversation preferences, owner authorization boundaries and a short
current-state section there. Record current branch/commit, verified checks and their
scope, unfinished work and pending decisions. Revalidate branch/commit and replace
stale state instead of appending transcripts. Keep credentials out of it. Do not
paste its contents into issues, commits, PRs, shared links or public logs. Public
roadmap facts belong in TODO/topic docs, not private session state. Do not introduce
custom OWNER.md/HANDOFF.md discovery or agent-memory conventions.

A saved publication configuration is a tool capability gate, not evidence of
current owner consent. If private rules require approval for each push, show exact
files/commits, validation and privacy findings and obtain that approval first.
Changed scope requires new approval. Never infer approval from a previous session.

## Worktrees, clones and other agents

Official **local Codex-managed worktrees automatically copy an ignored
AGENTS.override.md**. No `.worktreeinclude` entry is needed for it. This does not
apply to ordinary clones, remote worktrees or manually created Git worktrees.
Files already present are not overwritten and source symlinks are skipped; verify
the result and its current state rather than assuming freshness. Do not use a broad
copy rule to transfer private CSVs, databases, credentials or local settings. See
[official worktree behavior](https://developers.openai.com/codex/app/worktrees).

For an ordinary clone/manual worktree, the owner must deliberately provision the
private override through a trusted local action. Confirm it is ignored/untracked
in the destination before copying, then update its branch/commit context. A public
clone without it follows only shared/global guidance and the current task; it must
not invent the original owner's preferences or publication authorization.

Vendor instruction files, if needed, should be thin adapters pointing to AGENTS.md;
retain genuinely tool-specific settings, not a second copy of project rules.
Only use subagents when explicitly requested. Asking to plan, pick up or review a
ticket is such a request for the role agents below. Give each the applicable shared rules,
necessary private constraints and bounded task context. Do not assume full chat
inheritance or expose private data in a public/remote agent context.

## Model routing and agent files

[AGENTS.md](../AGENTS.md#models-and-roles) names the planner, builder and reviewer
models and how each tool routes a request. The repository publishes one agent file
per role and tool, so routing does not depend on anyone's personal settings:

| File | Tool | Role |
|---|---|---|
| `.claude/agents/planner.md` | Claude Code | Planner |
| `.claude/agents/builder.md` | Claude Code | Builder |
| `.claude/agents/reviewer.md` | Claude Code | Reviewer (no edit tools; its instructions forbid writing through the shell) |
| `.codex/agents/builder.toml` | Codex | Builder |

Each file pins a full model ID and an effort level, never a floating alias, and
holds only role rules that point back to AGENTS.md. OpenCode has no tracked file:
its agents name provider-specific model references, which depend on each user's
providers, and no tracked file carries a provider-specific model ID. Keep such
configuration in the ignored `.opencode/` directory or in user-level settings.
[OpenCode orchestration](#opencode-orchestration) describes the expected layout.

The pinned models are defaults. For one request the owner can name another model
and effort, for example "build ENG-123 with opus high", under the rules in
[Owner model override](../AGENTS.md#owner-model-override). How each tool applies it:

- Claude Code: the routing session passes the Agent tool's `model` and `effort`,
  which take precedence over the agent file's frontmatter, and repeats the owner's
  words in the agent's prompt so its self-check accepts the requested model. The
  `model` setting accepts only the aliases `opus`, `sonnet`, `haiku` and `fable`,
  so an override runs the latest model of that family, not a pinned ID. The
  transcript or `/tasks` row shows the model that ran.
- Codex: the agent file pins its model and no per-request override of a spawned
  agent is documented here, so the owner starts the Codex session on the requested
  model and effort, and that session does the builder's work itself.
- OpenCode: the orchestrator starts the same child agent with the requested model
  reference (`provider/model#variant`, looked up in the user's model catalog, never
  guessed) and quotes the owner's words in the child's prompt. The child session's
  stored model is the evidence. Without the orchestrator configuration, the owner
  switches the session to the requested model before giving the request.

Known limits:

- Claude Code picks up a new `.claude/agents/` directory only in a session started
  after the directory exists. Edits to existing files load without a restart.
- In the Claude desktop app, a session that runs in a worktree the app created
  from the main checkout did not load the worktree's agent files. It saw only the
  agents of the folder the session was opened on, and the main checkout had none
  yet. A session opened directly on the worktree folder loaded all three. Keep the
  main checkout's `main` current so its `.claude/agents/` matches; if a session
  does not list `planner`, `builder` and `reviewer`, it stops as AGENTS.md says.
- Codex loads project `.codex/` layers, including agents, only when the project or
  worktree is trusted in the user's Codex configuration. An untrusted worktree has
  no builder agent, and the session stops as AGENTS.md says.
- Personal settings can override the files: in Claude Code,
  `CLAUDE_CODE_SUBAGENT_MODEL` with `CLAUDE_CODE_SUBAGENT_MODEL_FORCE=1` replaces the
  model, `CLAUDE_CODE_EFFORT_LEVEL` replaces the effort, and a model allowlist can
  substitute another model. Each agent states its model in its first output line and
  stops when its system prompt names a different one, but that line is the model's
  own report. The model recorded in the session transcript, or the `/tasks` row in
  Claude Code, is the evidence.
- The files route work; they do not enforce the Build plan rule. `next` marks a
  ticket without a plan, and refusing such a claim is ENG-116.

To check a fresh Claude Code session, open it on a clone or worktree of the
branch as the session's own folder, ask it to list the available agent types, and ask each role agent to state
its model and effort and stop. Compare the answer with the subagent transcript.
For Codex, start a session in a trusted checkout and ask the `builder` agent the same.

## OpenCode orchestration

Since ENG-124, OpenCode is the primary interface. One routing session, the
`orchestrator`, runs every role of [Models and roles](../AGENTS.md#models-and-roles)
in child sessions, so nobody has to carry specs, results and review findings between
tools by hand. The workflow itself does not change: tickets, Gate A, a ticket's
first Build plan merged before a build, claims and worktrees, independent review,
per-scope publication approval and the owner's merge all work as
[tickets/README.md](../tickets/README.md) says. One orchestrator session may carry a
ticket from plan to finished build.

### Configuration

The agent files live in the ignored `.opencode/` directory of the primary checkout,
because they name provider-specific model references. OpenCode V2 finds that
directory from the primary checkout and from any worktree under `work/worktrees/`.
Each user writes their own copy with this layout:

| Agent | Mode | Model | Role and permission guards |
|---|---|---|---|
| `orchestrator` | primary, the project's `default_agent` | Claude Opus 5.5, medium | Routing session. Edit tool limited to ignored scratch paths; may start only the four role agents and `explore`. |
| `planner` | subagent | Claude Opus 5.5, medium | Planner. Edit tool limited to `tickets/*.md` and ignored PR-body drafts; configured without subagent access. |
| `sol-builder` | subagent | GPT-6.2 Sol, medium | Builder for frontier, high-risk or hard tickets. Edit tool limited to `work/worktrees/`. |
| `flash-builder` | subagent | DeepSeek Flash, high | Builder for routine, well-specified tickets. Same limits as `sol-builder`. |
| `reviewer` | subagent | Claude Opus 5.5, medium | Independent reviewer. Edit tool denied; the literal forms of mutating Git, `gh` and claim commands are denied. |

Project-wide rules in `.opencode/opencode.jsonc` ask the owner before the literal
`git push`, `gh pr create`, `gh pr edit`, `gh pr comment` and `gh api` commands, and
deny the literal forms of force-pushes, ref deletion, rebases, `gh pr merge` and
releases. Find each model reference with
`opencode models` and the variants with the model catalog; do not copy another
user's provider names. Check the result with `opencode debug agents`.

These permissions are best-effort safeguards against accidents, not a security
boundary. OpenCode checks the edit, subagent and question rules on its own tools,
and checks shell rules against the command text, so they stop an agent that uses
the expected tool or the literal command. They do not stop a command written another
way: in a test on OpenCode 2.4.4, a literal `git rebase` was denied, while
`git -C . rebase`, `bash -c 'git rebase ...'` and the same command started from a
Python subprocess ran. The same forms can push without asking. Shell commands run
with the user's authority and credentials, so an edit restriction does not stop a
shell command from writing a file anywhere the user can, and an agent with shell
access can reach Git and the GitHub API by paths no pattern list covers. The
repository `pre-push` hook runs the publication privacy guard, which is not an owner
approval check. Owner approval of each publication scope therefore still rests on the
agents following AGENTS.md and on the owner reviewing what was pushed. Everything else
in the agent prompts, such as "never plan" or "send the reviewer no builder
reasoning", is an instruction the model follows.

### Daily use

- **Start.** Run `opencode` in the primary checkout. The session opens on the
  `orchestrator`; its first line states its model. Start sessions in the primary
  checkout, not in a worktree, because the edit limits are relative to it.
- **New ticket.** Describe the work. The orchestrator has the `planner` file a ticket
  with proposed Goal, Requirements and Acceptance criteria and asks for Gate A.
- **Plan only.** Say `plan <ID>` (or `plan` for the `next --plan` queue). The planner
  prepares one planning branch and PR body and stops at `ready-to-push`.
- **Approve and build.** Approve Gate A in the conversation, approve the push of the
  planning branch, and merge the plan PR on GitHub. Then tell the same orchestrator
  session that the plan pull request is merged (or say `pick up <ID>` in a new
  session); the orchestrator runs the `git show origin/main:tickets/<ID>.md` and
  `python3 scripts/tickets.py spec <ID> --base origin/main` checks and starts the
  builder only when they pass. The orchestrator picks `flash-builder` or `sol-builder` from the
  ticket's tier, risk and Build plan, the builder claims and builds in its worktree,
  the orchestrator checks the evidence, asks you before each push, runs the `reviewer`
  for an independent ticket and sends findings back to the builder.
- **Plan gap during a build.** The builder blocks, commits its work and returns. A
  `planner` child proposes an answer; you are asked in the same session about every
  `owner`-class answer or one the orchestrator cannot verify, and about any
  gated-section change, which leaves the loop for a plan pull request. The amendment
  commit lands on the ticket branch and the builder continues; after three rounds the
  orchestrator reports the ticket state, the open questions and the amendment
  commits, and the ticket stays `blocked` with its claim. Each amendment is reviewed
  in the ticket's final pull request.
- **Resume.** Say `resume <ID>` in a new session. The orchestrator runs
  `python3 scripts/tickets.py resume <ID>`, reads the Handoff and continues the same
  role; a stale claim is taken over with `takeover`, a live one only with your consent.
- **Inspect child results.** The orchestrator lists each child's session ID. Open a
  child from the session list, or export it with `opencode session export <session-id>`;
  the stored model and variant in the export are the evidence of what ran, not the
  child's own model line.
- **Override the model.** Name it in the request, for example
  "build ENG-123 with gpt-6.2-sol high". The orchestrator starts the same child on
  that model for that request only, as [Owner model override](../AGENTS.md#owner-model-override) says.
- **Quota or provider failure.** The orchestrator never retries on another provider
  or a paid API by itself. It checks that the ticket branch and Handoff hold the
  state, reports the error and offers to wait, an override you name, or a fallback.
- **Fallback.** The Claude Code and Codex agent files stay in place. Say
  `pick up <ID>` in Claude Code, or start the Codex `builder`, exactly as before;
  the ticket's Handoff is the shared resume point, and `takeover` moves a stale claim.
- **Roll back.** Rename or delete `.opencode/` in the primary checkout. OpenCode then
  falls back to the user's global configuration, and the Claude Code and Codex
  routing above applies unchanged.

### Known limits

- OpenCode loads `AGENTS.md` files but not `AGENTS.override.md`. The orchestrator
  reads a private override explicitly and passes children only the constraints they
  need; children do not load it.
- Builder children are configured without subagent access (a best-effort guard, like
  the other permissions), so the orchestrator, not the builder, starts the
  independent review.
- A child's own model line is not proof. Some models omit it or answer "not stated";
  the child session's stored model is the evidence.
- Permissions are best-effort guards, not enforcement; see [Configuration](#configuration).
- The `precedent` class, the round count and the packet limits are instructions the
  orchestrator follows, not enforcement (ENG-125).
- Claude Code may not continue the same `builder` subagent, so its routing session
  starts a new `builder` subagent that continues the same claim from the Handoff.
- A permission that resolves to `ask` waits for the owner, so a builder told to push
  without approval stops until someone answers.

## Fresh-session verification

1. Open this repository as the project and start a **new** Codex session. For the
   CLI, `codex --cd /path/to/kurafolio` selects the intended repository.
2. Before editing, ask the following (do not request the full private file):

   > Without modifying files or accessing financial data, list the instruction
   > files discovered at startup and the files you explicitly read. If a root
   > AGENTS.override.md exists, follow its opening instruction to read ./AGENTS.md.
   > Summarize the project stack, one real test command, the private conversation
   > language and publication approval boundary. Report the current branch/commit
   > and any conflict with saved state. Do not quote private state or credentials.

3. In an owner checkout, verify the answer identifies the root override as the
   discovered file and AGENTS.md as explicitly read, and correctly states both
   shared constraints and the owner's private language/approval rules. A header
   labeled AGENTS.md alone does not prove which same-directory file was selected.
4. In a clean public clone without an override, expect shared AGENTS.md guidance
   only; absence of private owner rules is expected. Verify ignore/untracked status
   separately with the commands above. Repeat for any worktree actually used.
5. If the answer is incomplete or stale, inspect the selected project directory
   and any applicable overrides/size limits, then restart. Do not solve it by adding
   global fallback conventions or publishing private instructions.

File/guard tests can verify layout and leak protection. They cannot prove that a
particular fresh Codex session or a newly created worktree read/copied the files;
perform the corresponding check when that session/worktree is actually created.


## Repository role skills

The four reviewed public skills are
[PM](../.agents/skills/kurafolio-fintech-pm/SKILL.md),
[Architect](../.agents/skills/kurafolio-software-architect/SKILL.md),
[Developer](../.agents/skills/kurafolio-fullstack-developer/SKILL.md) and
[QA](../.agents/skills/kurafolio-qa-automation/SKILL.md).
Each references the single shared AGENTS.md and the canonical
[spec workflow](spec-development.md). Select an explicitly assigned role or an
authorized SDD stage. Discovery is availability, not approval to implement,
delegate or start four agents. No global configuration or runtime AI is required.

Only these four exact `.agents/skills/<role>/SKILL.md` files and the four agent
files in [Model routing and agent files](#model-routing-and-agent-files) have Git
traversal and publication exceptions. Everything else under `.agents/`, `.claude/`,
`.codex/` and `.opencode/`, private overrides and local planning artifacts remain
outside the public allowlist. Do not
add a broad exception or `agents/openai.yaml`. Git ignore matching can vary with
filesystem case behavior and `core.ignorecase`; ignoring alone is never publication
authorization. The guard requires literal allowlisted paths and actual component
spelling. Worktree inspection reads the eight
candidates only after checking every component for regular-file/directory safety;
symlinks, including dangling file or ancestor links, fail before reading targets.
Index and reachable-history checks still reject forbidden force-added content,
even when later deleted. Public role and agent prose participates in the English
check; private instructions remain excluded. Source-only Docker contexts and Python
package source/artifact allowlists exclude role skills and agent files independently.

In a fresh session, additionally ask it to list the four available role names and
descriptions without invoking them, explicitly read the assigned skill and its
shared references, then summarize its bounded responsibilities. Verify real
startup discovery in the intended checkout; file layout/tests alone do not prove
that a particular Codex session discovered skills. Keep discovery evidence distinct
from role execution, independent QA, remote claims and deployment.

## Shared writing skills

The tracked setup script and AGENTS.md travel with a clone or pull. The downloaded
skills do not: `.agents/skills/caveman/` and `.agents/skills/humanizer/` are ignored
local copies, and publication checks reject them even if force-added. The four
reviewed repository role skills above remain the only public skill exceptions.
No private override, maintainer home path or personal language preference is needed.

At the first development task in a new session, AGENTS.md asks the agent to run:

```bash
python3 scripts/setup_writing_skills.py --ensure
```

For each missing skill, the helper resolves the public upstream default-branch HEAD
and downloads the skill and license/notice files from that exact commit. This keeps
one installation internally consistent without pinning future installations to a
repository-managed version. Caveman comes from [JuliusBrussee/caveman](https://github.com/JuliusBrussee/caveman);
Humanizer comes from [blader/humanizer](https://github.com/blader/humanizer).
It downloads text only and runs no upstream installer, proxy, hooks or code. Each
`_origin.json` records the resolved commit, retrieval time and file hashes. Do not
commit any downloaded directory or receipt.

Existing valid SKILL.md files are kept without a network request, including manual
local copies. Their printed hash identifies the current bytes; presence alone is
not proof of freshness, upstream origin or an editorial quality check. A malformed,
partial or symlinked installation is reported for inspection and is never replaced.
Interrupted downloads leave no partial new skill directory. Each skill installs
independently; a successful first download is kept if the second fails.

Check availability without downloading or writing:

```bash
python3 scripts/setup_writing_skills.py --check
```

Exit status 0 means both skills are present with expected discovery metadata;
1 means one is missing, and 2 means setup could not complete. Review local changes
before moving or removing one generated skill directory to request a newer copy,
then run `--ensure` again. This is latest-when-missing, not an automatic overwrite
of working instructions on every task. Upstream changes may require a reviewed
bootstrap adjustment if metadata, paths or licenses change. HTTPS verification
stays enabled; an unavailable network or denied permission must be reported.

Use Caveman for transient agent-to-agent coding handoffs. Keep exact evidence and
clear permission boundaries. Use Humanizer for human-readable prose, with the
reader's purpose deciding structure and detail. Formal contracts and audit records
retain their required information. Repository instructions take precedence over
third-party style defaults. Load a relevant skill once and apply it while writing;
no separate LLM pass, external editing service or runtime AI is required.

Codex can discover repository-local skills under `.agents/skills/`. Start a fresh
session in this repository after pulling changed AGENTS.md instructions. Ask it to
identify the shared writing section, run the offline check and name which skill
applies to an agent handoff versus a PR. Verify any private override explicitly
includes AGENTS.md. See [official skill discovery](https://developers.openai.com/codex/skills/).
Other agent tools can read the same files manually or through a thin adapter to
AGENTS.md; they may not discover them automatically. A pull does not execute setup
by itself, and files/tests cannot guarantee that every human or agent follows a
writing style. Contributors remain responsible for the final text. CI performs
mocked offline bootstrap/privacy tests and never needs to download these skills.

## PR authoring and updates

[AGENTS.md](../AGENTS.md) routes every new PR and description update to the
[canonical template](../.github/pull_request_template.md). Its required sections,
evidence categories and conditional review aids take precedence over Humanizer's
stylistic suggestions. Prefer focused Markdown bullets and grouped modules. Keep
public descriptions free of private context; public review summaries must not link
to local reviewer files or expose owner approval evidence.

Before drafting, inspect the actual target base, head, full branch diff, current
implementation and relevant docs. Gather the Developer's commands/results, actual
CI runs and independently verified QA/architecture outcomes. Preserve missing
checks as NOT RUN and running CI as PENDING. Test skips do not establish coverage;
Developer self-tests do not establish independent QA. For a small PR, one summary
sentence, two change bullets and compact evidence entries can be enough.

Save the complete final body in an ignored file and run:

```bash
python scripts/check_pr_description.py --body-file private/publication/pr-body.md
```

The standard-library checker reads requirements from the template. It checks
headings/order, summary and file bullets, and explicit evidence statuses. It ignores
headings in comments/fenced examples and rejects empty optional sections. It does
not judge prose, verify test/CI/review claims, prove module coverage or authorize
publication. Review those separately and keep existing image/privacy/approval gates.

Use the exact validated file with `gh pr create --body-file` or
`gh pr edit --body-file`; an API tool must receive the same validated Markdown in
its body field. Never assume that GitHub inserts the template when a body is supplied.
Do not use commit-message autofill. After implementation or review changes, revise
the relevant sections as a whole, revalidate evidence/issue links and rerun the
checker instead of appending an unstructured status log. A lookup alone does not
update an existing PR: the local publisher explicitly sends its title and body.

In a fresh-session check, additionally ask the agent to locate the canonical PR
template, distinguish the four evidence categories and explain why Humanizer may
not collapse them into prose. File tests can verify routing and format behavior;
they cannot guarantee that every agent or contributor follows the standard.
