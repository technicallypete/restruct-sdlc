# Restruct SDLC

An agent-driven software delivery workflow for repositories using Codex and Claude Code. Restruct SDLC bundles
planning, implementation review, progress tracking and local session coordination so work can continue from
repository records instead of relying on a long chat history.

The human owner sets product direction and authority. A supervisor maintains Goals and Specs and reviews Plans
and Results. A coordinator organizes implementation workers, validation and handoffs. Role assignments are
explicit: the owner can choose Claude as supervisor and use Codex for specifications and architecture reviews.

## What's included

One `restruct-sdlc` entrypoint routes to the child skill needed for the current task. The three existing skills
remain complete children of the bundle, with their own instructions, references, templates and scripts.

| Skill | Capabilities |
|---|---|
| `sdlc-management` | Adopt the workflow; bootstrap management directories and project guidance; write Goal, Spec, Plan, Result and review artifacts; apply budgets, validation, integration, release and cleanup policies. |
| `repository-supervisor` | Recover supervision from committed records; review Plans and implementation evidence; manage dependencies, acceptance and progress; relay decisions to the coordinator. |
| `claude-session-handoff` | Discover and verify existing local Claude sessions; pin the intended coordinator; send authorized handoffs and check receipts; observe milestone notices; archive terminal-task handoff records. |

## Workflow features

- **Repository-based continuity.** Roadmap, progress, backlog, task artifacts and dated archives keep decisions,
  failures and acceptance history available across sessions and agents.
- **Clear ownership and bounded autonomy.** Separate product decisions, specification, planning, implementation
  and review responsibilities. Goals define scope, budgets, stop conditions and validation requirements.
- **Risk-based delivery.** Small presentation changes can use an authorized direct tier. Features use concise
  Plans; architecture, identity, authorization, migrations and public contracts retain stronger review gates.
- **Evidence-based acceptance.** Reviews examine the actual diff and validation evidence. A merge or passing
  test alone does not complete a Goal. Repair records preserve the full failure inventory and its disposition.
- **Integration and releases.** Parameterized branch and validation rules cover focused checks, review, merges,
  coordinator-owned affected post-merge suites, owner-requested or supervisor-recommended full local staging runs,
  full hosted RC qualification and owner-controlled promotion. The concrete
  hosted adapter documents GitLab; other providers require explicit adaptation.
- **Efficient coordination.** Milestone observation, explicit owner-decision notices, bounded context and safe handoffs reduce
  repeated status reads. Supervisors send needed decisions promptly; routine coordinator polling belongs to
  the observer rather than the supervisor.
- **Planned parallel implementation.** Goals/Specs record priority from owner direction or supervisor judgment,
  normally high. Plans target 3–5 implementation workers for high or 1–3 for low whenever feasible within
  ownership, dependency, native/resource and budget limits. Kickoff follows the accepted allocation.
- **Usage and cost management.** The default checkpoint is every 2 percentage points of shared seven-day
  account allowance used during implementation. At the next safe handoff, the coordinator and supervisor
  compare progress with remaining work. Owners can adjust the interval and reserve capacity for closeout.
  The shared allowance reading is separate from per-task API spend and the Goal’s attempt budget.
  [Budget policy](sdlc-management/references/budgets.md)
- **Agent context refresh.** Workers checkpoint useful state before native context compaction. When a fresh
  worker takes over, a scoped handoff carries its source, outstanding checks, limits and next action.
  The parent Goal keeps its attempt count. [Context controls](sdlc-management/references/token-controls.md)
- **Focused testing and live design review.** Verify that focused selectors actually run the intended tests.
  For mock-driven UI work, screen-family owners compare the running app with the specified frames and include
  the live/mock pairs in their merge request. [Validation guidance](sdlc-management/references/validation-integration.md)
- **Continuous resource accountability.** Record containers, images, volumes, networks, worktrees and scratch
  as they are allocated and removed. Reconcile at every handback/batch end and after interruptions; reclaim
  finished worker trees immediately. Abandoned resources block new resource-consuming work. Restart recovery
  and focused cleanup-failure proofs are required; active ownership and minimal required evidence stay explicit.
- **Project resource attribution.** Require project/run labels for exclusively owned Docker resources created
  by Compose or direct commands; use explicit Compose project names and retain compact exact-ID/recovery records
  for anonymous/shared exceptions. Label discovery adds no separate cleanup manifest or removal authority.
- **Project-local configuration.** Adoption guidance covers shared and local Claude permissions, optional Codex
  model defaults, ignored private files under the integration checkout's `.local/`, and supported home-state
  fallbacks for isolated workers.
- **Workflow maintenance.** Changes to reusable rules also update the adopting repository's corresponding live
  guidance, so the current project receives the change as well as future adopters.

## A typical Goal from architecture research to staging

This example uses Codex as supervisor, Claude Code as coordinator and `staging` as the integration target.
Each child Goal follows the middle loop. The epic brings those reviewed changes together for qualification.

```mermaid
flowchart TD
    owner["Owner defines the product outcome and sets authority"] --> research["Owner and Codex research architecture, constraints and tradeoffs"]
    research --> architecture["Owner settles the architecture and product decisions"]
    architecture --> spec["Codex supervisor writes the Goal and Work Spec from those decisions"]
    spec --> plan["Claude Code coordinator prepares the implementation Plan"]
    plan --> review{"Supervisor accepts the Plan?"}
    review -->|Revise| plan
    review -->|Release execution| dispatch["Coordinator assigns workers and isolated worktrees"]
    staging["Current staging tip"] --> epic["Create the epic branch"]
    epic --> work["Workers implement on child task branches"]
    dispatch --> work
    work --> checks["Local harness runs focused tests"]
    checks --> mr["Child MR targets the epic branch"]
    mr --> gate{"Hosted fast checks and source review pass?"}
    gate -->|Repair and retest| work
    gate -->|Authorized merge| merged["Run affected tests on the merged epic commit"]
    merged --> result["Coordinator hands back Result, evidence and cleanup"]
    result --> accept{"Supervisor accepts the Goal?"}
    accept -->|Correction needed| work
    accept -->|Goals integrated| final["Epic MR targets staging"]
    final --> qualify["Run full local qualification on the reviewable candidate"]
    qualify --> ready{"Integration review and required checks pass?"}
    ready -->|Repair and recheck affected coverage| work
    ready -->|Authorized merge| landed["Merge epic into staging"]
    landed --> closeout["Verify merged content, reclaim resources and record final acceptance"]
```

The coordinator can open the epic MR as the last child finishes. The supervisor records each child’s
acceptance after reviewing its Result. Promotion from staging to a release follows the owner’s release policy.
[Branch and qualification guidance](sdlc-management/references/validation-integration.md#epic-integration-branches)

## Release candidates and tags

When a repository adopts RC qualification, the promotion merge request runs the full hosted suite on
the exact tagged commit. The example below uses `staging` for integration and `main` for releases.

```mermaid
flowchart TD
    series["Owner requests an RC or authorizes a series"] --> cut["Fetch staging and record the selected commit"]
    cut --> tag["Create an immutable annotated RC tag, e.g. v1.2.0-rc.1"]
    tag --> mr["Open a promotion MR from a temporary branch at the tag to main"]
    mr --> ci{"Full hosted qualification passes?"}
    ci -->|Failed candidate retired| close["Keep tag and evidence, close MR, remove temporary branch"]
    close --> repair["Integrate the repair through staging"]
    repair -->|Next RC in the authorized series| cut
    ci -->|Yes| promote["Merge to main when the owner authorizes promotion"]
    promote --> verify["Verify merged content and remove the temporary branch"]
    verify --> stable["On separate owner direction, create the stable tag, e.g. v1.2.0"]
```

The RC tag and its test evidence remain available after promotion or closure. The owner can authorize publishing
a release separately. [RC promotion policy](sdlc-management/references/validation-integration.md#owner-controlled-rc-promotion-option)

## Default models by role

| Role or phase | Model and reasoning effort |
|---|---|
| Routine supervision and handoffs | Codex `gpt-6.2-sol`, medium |
| Delegated Goal drafting, Plan and Result reviews | Codex `gpt-6.2-sol`, high |
| Work Spec drafting | Codex `gpt-6.3-astra`, medium for routine specs and high for architecture, permissions or data lifecycle changes |
| Implementation planning and substantive task-context packets | Claude Fable 5.2, high |
| Coordinator dispatch and tracking | Claude Sonnet 5.6, high. The owner can select Opus 5.6, high. |
| Implementation and routine test execution or reporting | Claude Opus 5.6, high |
| Test-failure diagnosis and corrective work | Claude Fable 5.1, high. Escalate to xhigh when the cause is uncertain, a fix fails again or the correction grows substantially more complex. |
| Difficult architecture, security, migration or lifecycle reviews | Codex `gpt-6.2-sol`, xhigh when the scope warrants it, including difficult concurrency reviews. |

If Fable’s weekly allowance is confirmed exhausted, planning and test corrections use Opus 5.6 at xhigh
until the allowance resets. Explicit owner selections take precedence. The coordinator records the actual
model and effort when available. [Claude model and fallback policy](sdlc-management/references/budgets.md) ·
[Codex supervisor and delegation defaults](sdlc-management/references/coordination.md#codex-supervisor-model-and-delegation-defaults--owner-direction-2026-10-20)

## Distribution layout

```text
sdlc-skill/
  README.md
  LICENSE
  MANIFEST.tsv
  SKILL.md
  agents/
  sdlc-management/
  repository-supervisor/
  claude-session-handoff/
```

`MANIFEST.tsv` records packaged file hashes and origins. The bundle's parent skill is the discovery entrypoint;
the children are loaded through it rather than installed separately. The repository root is the complete skill
bundle, so it can be checked out directly at `distributions/skills/restruct-sdlc/`. Both agent skill directories
can then use relative aliases to that directory. A submodule checkout uses the same layout and must be initialized
before its skills are available; adopting it still requires the documented installation/helper checks.

## Install and adopt

1. Copy this repository's complete root contents, excluding its `.git` metadata, into your repository at
   `.agents/skills/restruct-sdlc/` and commit it. See the safe copy procedure in
   [installation guidance](sdlc-management/references/adoption.md#installing-the-skills). Keep the files together.
   If an installation already exists, compare it and agree on an update before replacing anything; do not copy
   through a symlinked destination.
2. For Claude discovery, optionally create the relative alias
   `.claude/skills/restruct-sdlc -> ../../.agents/skills/restruct-sdlc` where no conflicting entry exists.
3. Ask your agent to use `restruct-sdlc` to adopt the workflow. Start with the bundled
   `sdlc-management/references/adoption.md` and `sdlc-management/templates/parameters.example.json`.
   Choose your roles, canonical documents, release directory, branches, validation commands and budgets.
4. Review the adoption changes and run the supplied checker. Adoption creates missing files and proposes
   changes for existing files instead of silently overwriting project governance.

Adoption can establish:

```text
AGENTS.md
CLAUDE.md
docs/agents/
management/
  SUPERVISOR-HANDOFF.md
  BUDGET_POLICY.md
  <release>/
    ROADMAP.md
    PROGRESS.md
    BACKLOG.md
    goals/
    specs/
    plans/
    results/
    archive/
```

The templates also cover ignore rules and an optional `.codex/config.toml`. Existing project documents and
settings are reconciled explicitly. Installation alone does not bootstrap a project, assign an agent role,
start sessions or enable an observer.

## Requirements and limits

The supplied helpers use Python 3 and its standard library. Git and an agent environment that can read local
skills are required for the repository workflow. Configure your project's own build, test and CI commands;
the bundle does not provide an application test suite or install application dependencies.

The Claude session helper additionally requires Linux process visibility and a compatible local Claude Code
interface. Its transport uses a version-sensitive local interface; consult its bundled compatibility and
handoff documentation before enabling it. macOS and native Windows session transport are not supported by
this package. Session creation, permission changes, merges and publication still require their applicable
owner authority and native tool permissions.

Earlier installations with three separate top-level skill directories should migrate to the whole bundle,
retarget project references, and retire old copies under an explicit adoption decision. Personal skill
installation is not the supported default; the committed repository copy keeps the team on the same version.

## License

MIT. See the distribution's `LICENSE` and the notices retained in the bundled skills.

## Task context without another canonical document

The [task-packet procedure](sdlc-management/references/task-context-packets.md) and
[template](sdlc-management/references/task-context-packet-template.md) let one
preparer assemble verified role/phase extracts for reuse. Generated packets stay
private in ignored task evidence, with exact source bindings and freshness checks;
they are not committed Spec appendices or substitutes for native authority. Live
guidance explicitly selects the route. Broader governance reorganization is separate.
