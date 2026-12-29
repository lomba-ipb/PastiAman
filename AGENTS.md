# AGENTS.md — PastiAman

PastiAman helps people buying and selling through WhatsApp, Instagram, or
Facebook agree on an item's condition before shipment and compare it with
what arrives. The central record is the condition revision both parties approved.

> Gemini investigates. Django enforces the rules. Humans make the decisions.

## Working agreement

- Implement the requested feature through to working, tested behavior.
- For a chat-only or planning request, leave the repository untouched.
- For local-only work, do not push. Push only when the user authorizes it.
- **Never push more than 400 changed lines. Aim for 100–250 per batch.**
- Work on one reviewable behavior at a time. Keep the app usable between batches.
- Preserve other contributors' work, including staged and uncommitted changes.
- Ask before changing the architecture, security model, or agreed product scope.
- Follow IPB Tech League rules on AI assistance, originality, and disclosure.
  The team must be able to review and explain the implementation.

## Deliver features in small batches

Before editing, read `README.md`, the relevant app code, and its tests. Check:

```bash
git status --short --branch
git log -5 --oneline
```

Identify the actor, expected result, and failure cases. For a larger feature,
briefly outline the batches and affected apps before starting the first one.

1. Pick the smallest behavior you can demonstrate or test independently.
2. Implement it with its tests and any required migration.
3. Run the relevant checks and review the diff before adding more scope.
4. When authorized, commit and push this batch before starting the next.
5. Verify the remote commit, then repeat until the feature is complete.

For example, split deal invitations into these batches:

- Store expiring, single-use invitations with a migration and expiry tests.
- Let a participant issue an invitation; test unauthorized requests.
- Let the recipient accept once; test expired links and simultaneous attempts.
- Add the invitation UI and verify both participants' flows on mobile.

If a batch grows too large, split it at a behavior boundary. Keep unfinished
entry points hidden. Never postpone all testing until the last batch.

## Git and the 400-line limit

Count **additions + deletions across the entire outgoing diff**.
A replaced line counts as one deletion and one addition.
Exactly 400 is allowed. Anything larger must be split before pushing.

- Count tests, migrations, docs, configuration, generated text, and lockfiles.
- Review binary assets separately. Git does not report their size in lines.
- Do not hide changes through minification, omitted tests, or binary conversion.
- Several small commits sent together still count as one push.
- Prefer one focused commit per push on the same feature branch.
- Use branches such as `feat/deal-invitations` or `fix/stale-approval`.
- Use Conventional Commits, e.g. `fix(deals): reject stale approvals`.
- Never push to `main`, merge a PR, or rewrite shared history without explicit permission.
- Do not force-push, bypass hooks, or discard someone else's changes.

### Before committing

Stage only your files or hunks with `git add <paths>` or `git add -p`.
Check the whole index, including anything staged before you started:

```bash
git diff --cached
git diff --cached --check
git diff --cached --shortstat
```

If the index contains unrelated work, stop and isolate your changes safely.
A small staged diff does not guarantee a small push.

### Before every authorized push

Fetch the latest remote state and confirm the destination branch:

```bash
git fetch origin
git branch --show-current
```

Choose the comparison base for the branch you intend to push:

- Existing branch: use its current remote tip, `origin/<branch>`.
- First push: use the merge base with the agreed parent branch, normally `origin/main`.
- Stop if the base is unclear, the fetch fails, or the remote branch has diverged.

Set `base` using **one** of these examples in Bash:

```bash
base=origin/feat/deal-invitations       # Existing remote feature branch
# OR, for a new branch based on main:
base=$(git merge-base origin/main HEAD)
```

Review all outgoing commits and files, then add the insertion and deletion totals:

```bash
git merge-base --is-ancestor "$base" HEAD
git log --oneline "$base"..HEAD
git diff --check "$base" HEAD
git diff --numstat "$base" HEAD
git diff --shortstat "$base" HEAD
```

Stop if any check fails, the diff includes unrelated work, or the total exceeds 400.
If the change cannot be split safely, report the blocker instead of pushing it.
Push only the intended branch. Verify its remote SHA matches `git rev-parse HEAD`
using `git ls-remote origin refs/heads/<branch>` with the actual branch name.

## Architecture and current state

Keep a modular monolith: one Django project with seven domain apps.
The scaffold uses SQLite locally, Django auth, and `templates/base.html`.
The integration modules are placeholders. Check settings, migrations, and
`requirements.txt` before assuming a planned service is available.

| Area | Target |
|---|---|
| Web | Django Templates, Tailwind CSS, HTMX, vanilla JavaScript |
| Data | Supabase PostgreSQL and private Supabase Storage |
| Inspection | Gemini via Google Gen AI SDK, function calling, Pydantic, Pillow |
| Deployment | Django on Vercel with bounded, resumable requests |
| Optional 3D | SparkJS and Three.js for viewing derived assets |
| Payments | Simulated escrow only; no real money |

Do not add a separate SPA, API framework, microservice, queue, or agent framework
without approval. Prefer Django features and existing dependencies.

### Where code belongs

| Path | Responsibility |
|---|---|
| `config/` | Settings, root URLs, ASGI and WSGI entry points |
| `apps/core/` | General pages, abstract models, shared validators and mixins |
| `apps/accounts/` | Authentication, registration, profiles and social links |
| `apps/deals/` | Participants, invitations, terms, revisions, approvals and deal history |
| `apps/evidence/` | Guided capture, uploads, photo metadata and derived 3D assets |
| `apps/inspections/` | Presell and postsell runs, tool calls, findings and activity |
| `apps/disputes/` | Complaints, versioned reports, human review and resolution |
| `apps/payments/` | Simulated holds, releases, refunds and payment events |
| `integrations/gemini.py` | Gemini API requests and responses |
| `integrations/storage.py` | Private storage operations and signed URLs |

Keep business rules in the owning app. Add modules only when needed:

- `views.py` handles HTTP; `forms.py` validates user input.
- `models.py` defines relationships, constraints, and local invariants.
- `services.py` performs writes and state transitions; `selectors.py` reads data.
- `permissions.py` checks what the actor may do on the specific object.
- Reuse the same services from views, admin actions, and authorized AI tools.
- Avoid circular imports and signals that hide consequential state changes.

## Deal and evidence rules

Build the MVP around this sequence:

1. A participant creates a private deal and invites the other party.
2. The seller uploads guided presell photos and declares known defects.
3. Gemini checks coverage and requests missing or unclear views.
4. Buyer and seller approve the same condition revision before shipment.
5. After delivery, the buyer uploads matching views for comparison.
6. The buyer reviews the findings. Either participant may open a dispute.
7. Humans review the report and decide the outcome.

Prioritize this flow and the visible agent timeline over escrow simulation,
3D viewing, advanced profiles, and extra product categories.

### Identity and transitions

- Buyer and seller are roles on a deal. One account can play either role.
- Reference users through `settings.AUTH_USER_MODEL` or `get_user_model()`.
- Coordinate any user model change before altering authentication migrations.
- Use UUIDs for public deal IDs and random, expiring, single-use invitation tokens.
- Check membership, role, and current state on every protected operation.
- Keep separate, explicit states for deals, inspections, disputes, and payments.
- Use `transaction.atomic()`, constraints, and appropriate concurrency controls.
- Make retries safe and record the actor, action, target, and time of consequential changes.
- Use `DecimalField` for money. Never let the client set ownership or settlement status.
- Require both parties to approve the same simulated release or refund outcome.

### Revisions and originals

- Bind each `Approval` to a specific `ConditionRevision`, not just a `Deal`.
- A change to price, description, defects, terms, or photos creates a new revision.
- Require fresh approvals. Preserve prior revisions, originals, and approval history.
- Keep delivery photos separate. Compare them against the locked presell revision.
- A seller replacing a photo after buyer approval must not retain that approval.
- Keep the original photos authoritative. A preview or 3D model cannot replace them.
- The complete transaction must work even if 3D processing fails.

### Private uploads

1. Django checks the participant, deal, evidence stage, and permitted angle.
2. Issue a short-lived signed upload URL for a unique, non-overwriting object path.
3. The browser uploads directly to private storage, not the Vercel filesystem.
4. Django verifies the uploaded object, actual file type, size, and expected path.
5. Record the uploader, timestamp, angle, stage, deal, applicable revision,
   object identifier, file digest, content type, and size.

Authorize reads before issuing temporary access. Never publish private evidence.
Keep CSRF protection enabled. Keep secrets and privileged keys on the server.
Use placeholders in `.env.example`. Do not log credentials, signed URLs, or photos.

## Inspection agent

Keep orchestration in `apps/inspections/agent.py`, tool implementations in
`tools.py`, validation in `schemas.py`, and prompts in `prompts.py` as needed.

- Load only evidence the current actor may access for this deal.
- Let Gemini select from an explicit allowlist of tools.
- Validate every argument, evidence reference, and structured result in Django.
- Treat uploaded content and model output as untrusted. Never run arbitrary code or SQL.
- Save each `InspectionStep` and its result against the `InspectionRun`.
- Bound tool calls, retries, and request duration. Resume from saved progress.
- Handle timeouts, rate limits, and invalid responses without duplicating actions.
- Show actual tool results in **Aktivitas Agen**. Never simulate successful execution.

Allowed tool examples: `get_deal_context`, `list_evidence`, `load_pair`,
`check_image_quality`, `request_view`, `save_finding`, and `draft_report`.

Link each `Finding` to the relevant photos. Use these classifications:

- `UNCHANGED`
- `KNOWN_DEFECT`
- `POSSIBLE_NEW_DEFECT`
- `INSUFFICIENT_EVIDENCE`
- `POSSIBLE_ITEM_MISMATCH`

If the sole is missing from a shoe comparison, request that view instead of
claiming the shoe is undamaged. Never infer fraud, intent, or fault from images.

Gemini may draft a report. A human must approve that version before sharing.
Never let Gemini approve terms, alter originals, resolve disputes, or move funds.

## Frontend

- Extend `templates/base.html`. Reuse `templates/components/` and `templates/layouts/`.
- Place domain templates in `apps/<app>/templates/<app>/` and assets in `static/`.
- Use Bahasa Indonesia for user-facing text and English for code and technical docs.
- Design for phones first. Use semantic HTML, labels, and keyboard-accessible controls.
- Use HTMX for forms, partial updates, and inspection progress.
- Use vanilla JavaScript for camera access, previews, uploads, comparisons, and 3D.
- Provide loading, empty, error, and retry states. Keep authorization in Django.

## Verification and handoff

Use the project virtual environment and install from `requirements.txt` as needed.
Run focused tests during development, then these checks before shipping a batch:

```bash
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test
```

- Include migrations with model changes. Never delete shared migrations to fix local setup.
- Apply migrations only to an appropriate local or test database unless authorized.
- Test the happy path, rejected permissions, invalid states, and relevant retries.
- Cover stale approvals, expired invites, and cross-deal access when applicable.
- Mock Gemini and storage in automated tests. Do not use production data or API credits.
- Verify UI changes in a browser at mobile width, including HTMX and failure states.
- Update setup instructions and `.env.example` when dependencies or configuration change.
- If verification fails or cannot run, report the exact blocker. Do not claim success.

For each batch, report behavior changed, checks run, additions and deletions,
commit SHA and push status if applicable, and what remains. At completion,
give the user a short way to verify the feature end to end.
