# PastiAman

Projek ini dibuat untuk lomba *Software Development* **IPB Tech League 2026**.

## Prasyarat

- Python 3.12+

## Cara Menjalankan

1. Buat *virtual environment*:

   ```bash
   python -m venv env
   ```

2. Aktifkan *virtual environment*:

   - **Windows**
     ```bash
     env\Scripts\activate
     ```
   - **macOS / Linux**
     ```bash
     source env/bin/activate
     ```

3. Pasang dependensi:

   ```bash
   pip install -r requirements.txt
   ```

   Salin `.env.example` ke `.env` di samping `manage.py`. Buat kunci unik
   dengan perintah berikut dan isi `SECRET_KEY` di dalam tanda petik tunggal.

   ```bash
   python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"
   ```

   Kosongkan `SUPABASE_URL` untuk memakai gambar lokal. Untuk Supabase,
   unggah semua WebP dari `static/images/landing/` ke folder `landing/` di bucket
   publik `assets`, lalu isi `SUPABASE_URL` dengan URL proyek tanpa garis
   miring di akhir. Gambar publik dapat dimuat tanpa `SUPABASE_SECRET_KEY`.
   Simpan foto transaksi di bucket privat `evidence`.

   Variabel lingkungan server diprioritaskan atas `.env`. Gunakan proyek
   pengembangan untuk lokal dan Preview, serta proyek produksi untuk
   Production. Di produksi, atur `DEBUG=False`, `SECRET_KEY` khusus produksi,
   dan `ALLOWED_HOSTS` berisi nama host yang dipisahkan koma.

4. Unduh [Tailwind CSS CLI v4.3.5](https://github.com/tailwindlabs/tailwindcss/releases/tag/v4.3.5)
   untuk sistem operasi dan arsitektur kamu. Simpan di direktori proyek dengan
   nama `tailwindcss.exe` di Windows atau `tailwindcss` di macOS/Linux. Di
   macOS/Linux, jalankan `chmod +x ./tailwindcss` setelah mengunduhnya.
   Buat stylesheet landing page, beranda, halaman akun, dan inspeksi dengan perintah berikut:

   ```bash
   ./tailwindcss --input styles/landing.css --output static/css/landing-tailwind.css --minify
   ./tailwindcss --input styles/homepage.css --output static/css/homepage-tailwind.css --minify
   ./tailwindcss --input styles/auth.css --output static/css/auth-tailwind.css --minify
   ./tailwindcss --input styles/inspections.css --output static/css/inspections-tailwind.css --minify
   ```

   Tambahkan `--watch` untuk membangun ulang stylesheet saat template atau CSS berubah.

5. Jalankan migrasi basis data:

   ```bash
   python manage.py migrate
   ```

6. Jalankan server pengembangan:

   ```bash
   python manage.py runserver
   ```

7. Buka <http://127.0.0.1:8000> di browser.
   Klik **Masuk** untuk membuka `/akun/masuk/`. Jika belum punya akun,
   daftar di `/akun/daftar/`. Setelah masuk atau mendaftar, kamu akan
   diarahkan ke `/beranda/`.

## Photo quality checks

Install the pinned requirements above to include Pillow. Run
`python manage.py test apps.inspections.test_quality` to test with synthetic
patterns and the intact and damaged AI-generated shoes in `apps/inspections/testdata/`. The blur
test applies a Gaussian blur in memory. No credentials are required.

`check_image_quality(image_bytes)` accepts still JPEG and PNG files up to 10 MiB
and 20 megapixels. Unreadable, unsupported or oversized images and photos with a
short side below 480 px require replacement. Exposure and low edge detail flag
otherwise usable photos for review. The thresholds are provisional. Low-texture
surfaces can also have low edge detail.

## Gemini shoe view and defect checks

Run `python manage.py test apps.inspections`
after installing the requirements. Tests use generated photos and a mock HTTP
transport, with no API key. The tests crop the intact shoe in memory to compare
an off-center but complete view with a view missing the toe. Pillow measures
image quality. Tests supply mock region and defect observations, so they verify
Django's decisions without measuring model accuracy.

The internal `inspect_photo_view` function sends one authorized JPEG or PNG to
Gemini per attempt. Set `GEMINI_API_KEY` on the server for live use. The default
`GEMINI_MODEL` is `gemini-3.5-flash-lite` and `GEMINI_TIMEOUT_SECONDS` defaults to
20 (allowed range 1–30). Provider errors are separate from retake recommendations.

Each inspection uses one stateless Gemini Interactions request with native
function calling. Guided photos allow `record_view_observations` or
`request_view`. Close-ups allow `record_closeup_observations` or `request_view`.
Django selects the authorized photo, validates the arguments against the
corresponding observation schema and computes coverage and retake reasons.
A replacement proposal needs a supported reason and an empty defect list.
Local blur checks can still require a retake after an observation call.

Only a single allowed call can run. Missing, mixed, multiple or invalid calls
follow the invalid-response retry policy without a second request in the same
attempt. Activity records store the executed `function_name` alongside the
inspection tool. Local rejections and provider failures leave it empty.
Run `python manage.py test apps.inspections.test_functions` to exercise the SDK
with mocked native calls, storage and a simulated clock.

For single-shoe side views, `left` and `right` describe where the toe points in
the photo. Gemini reports the observed angle and one status for each region
required by the requested angle. Django accepts a matching view only when the
shoe is visible and every required region is `VISIBLE`. A region marked `MISSING`
requires a retake. An omitted, duplicated or unexpected region is a provider
error. Use `retake_reason`, `missing_regions`, `partial_regions` and
`unclear_regions` to explain what needs to be photographed again.

For cropped photos, missing or partial regions take priority over an unknown
angle or a left/right disagreement. Django returns `INCOMPLETE_VIEW` and keeps
the observed angle. A different view (e.g. front instead of sole) or a complete
side view facing the wrong way still returns `WRONG_ANGLE`.

If the view otherwise passes, a Pillow sharpness score below 8 triggers
`POSSIBLE_BLUR`. Django preserves the region assessments and withholds defect
findings. Exposure warnings alone remain advisory. Malformed or contradictory
Gemini responses still raise provider errors even when the photo is blurry.

Each presell response includes up to five visible defect observations for human
review. Check `evidence_sufficient` first. An insufficient view requires a retake
and must have an empty `defects` list. On a sufficient view, an empty list means
no defect was reported in that photo. It says nothing about unseen areas.

### Optional defect close-ups

Call `inspect_defect_closeup("shoes", image_bytes)` from `apps.inspections.tools`
for an authorized presell detail photo. A crop can show a tear or a detached
sole without showing the whole shoe. Close-ups never count toward the six
required views. A failed guided view does not trigger a second request.

Check `detail_sufficient` before reviewing `defects`. A clear detail can have
zero to five findings. A retake returns no findings and a `retake_reason` of
`ITEM_NOT_VISIBLE`, `UNCLEAR_VIEW` or `POSSIBLE_BLUR`. The same local image
limits, blur threshold and provider error handling apply to both modes.
Run `python manage.py test apps.inspections.test_closeup` for the offline tests.

### Presell inspection planning

Call `apps.inspections.agent.plan_presell_inspection(category, photos, results)`
with the active `InspectionPhoto` records for one authorized revision. Use a
unique evidence ID per photo, one `GUIDED` photo per available angle and
`CLOSEUP` photos without angles. Key the completed tool results by evidence ID.
Only pass server-side results from this revision.

The planner selects one action without reading images, calling Gemini or
saving progress. It checks guided views in capture order, then close-ups in
submission order. Missing views and guided retakes block review. Optional
close-up retakes remain visible without blocking review. A `GeminiError` in
the results pauses planning with `FAILED` and no action. Run
`python manage.py test apps.inspections.test_agent` for offline examples.

### Execute one presell step

Call `apps.inspections.agent.execute_presell_step(category, photos, results, load_image)`
with the same planner inputs. The caller must scope photos and results to one
authorized revision. Its `load_image(evidence_id)` must check access for the
current actor and return original bytes. Raise `PermissionDenied` for denied
access and `OSError` or `KeyError` for unavailable evidence.

Each call loads at most one photo and makes at most one Gemini request.
Keep the returned `results` for the next call and collect each non-null `step`
for activity history. The updated `plan` pauses on failure, missing evidence
or readiness for review. Calling again while paused returns `step=None`.
Progress is in memory. Run `python manage.py test apps.inspections.test_execution`
with mock storage and Gemini HTTP responses to exercise the sequence offline.

### Resume a presell inspection

Start with `PresellProgress(deal_id=..., revision_id=..., photos=tuple(photos))`
from `apps.inspections.schemas`. In `apps.inspections.agent`, call
`progress = resume_presell_inspection(progress, load_image)` once per attempt.
Read `plan_presell_progress(progress)` for the current status and coverage.
Keep checkpoints server-side. The caller owns persistence, access checks
and scheduling.

For `RETRY_PENDING`, resume at or after `progress.retry.retry_at`. Early calls
do no work. Temporary Gemini failures and storage outages allow three total
attempts per photo, with 5 and 20 second waits or a longer HTTP Retry-After.
Invalid model output allows two attempts. Report missing objects with
`FileNotFoundError` or `KeyError`, temporary outages with other `OSError`s and
denied access with `PermissionDenied`. Missing objects and configuration errors stop.

For an authorized successor revision, call `update_presell_evidence(progress,
photos, deal_id=..., previous_revision_id=..., revision_id=...)` with the full
active set. Keep IDs only for unchanged originals. Retain the old checkpoint
for prior findings. The new checkpoint keeps step history and drops superseded
assessments. Run `python manage.py test apps.inspections.test_progress` offline.

### Checkpoints and execution history

Use the version 1 helpers in `apps.inspections.agent` with trusted server data.
After authorizing the deal, revision and photos, run one attempt at a time.

```python
before = restore_checkpoint(saved_data)
after = resume_presell_inspection(before, load_image)
record = build_execution_record(before, after)
checkpoint = serialize_checkpoint(after)
```

Use `serialize_checkpoint(initial_progress)` for the first JSON object. Keep
each non-null `record.model_dump(mode="json")` alongside the updated checkpoint.
An early retry or another unchanged call returns no record. Capture the record
before the next attempt or revision change. Sequence numbers follow the retained
step history across revisions. These helpers perform no database writes.
Run `python manage.py test apps.inspections.test_checkpoint` offline.

### Presell database fields

`InspectionRunBase` and `InspectionStepBase` in `apps.inspections.models` are
abstract Django models. Concrete runs supply the deal and revision. Concrete
steps supply the `run` foreign key and evidence reference. The database checks
the presell stage, status, positive schema version, step outcome, nonnegative
duration and positive sequence unique within each run. Include `updated_at`
when saving selected run fields. Run `python manage.py test apps.inspections.test_models`
to exercise these rules with temporary tables and mocked results.

In `apps.inspections.persistence`, `run_fields(progress)` maps a checkpoint to
run columns. `step_fields(run_id, before, after)` maps one attempt or returns
`None`. For Django `values()` rows, call `restore_run(row, run_id=..., deal_id=...,
revision_id=..., photos=...)` with the authorized IDs and ordered photo tuple.
Pass that run's progress to `restore_step(row, run_id=..., progress=...)`.
The caller supplies the authorized scope. Run
`python manage.py test apps.inspections.test_persistence` to exercise temporary
tables in Django's test database. Production tables are still pending.

Run `python manage.py test apps.inspections.test_relationships` to exercise
temporary UUID foreign keys for deals, revisions and original photos. Pass
canonical string IDs to the checkpoint helpers. They compare UUID columns
returned by Django against those strings. The test fixture derives the allowed
photos from the revision and rejects cross-deal links. It uses both generated
shoe photos, mocked inspection results and a simulated retry clock.

### Reserving a presell attempt

After authorization, pass the run and its restored checkpoint to
`apps.inspections.services.acquire_presell_lease(run, progress)`. It returns a
server-only UUID for 60 seconds or `None` when the run is busy, waiting for a
retry or has no work. A stale or invalid checkpoint rolls back the claim.
At expiry another request can claim the run with a new token. Only
`release_presell_lease(run, token)` with the current unexpired token can
clear the reservation. These operations leave progress and activity unchanged.

### Executing a reserved presell attempt

After authorization, call `apps.inspections.services.execute_presell_attempt(run,
progress, load_image)` in autocommit mode. It claims the run before loading
one original. The loader must recheck access. Storage and Gemini run outside
transactions. Busy or ineligible calls return `None` without loading a photo.

The service returns the saved step after committing the checkpoint, activity
and lease release together. An expired or replaced lease raises `ValueError`
and rolls back the result. Reload progress before trying again. A provider
request can still overlap another after expiry. Unexpected errors trigger
best-effort release of the caller's lease and propagate to the caller.

Run `python manage.py test apps.inspections.test_leased_execution apps.inspections.test_leases`
with mocked storage, inspection results and a simulated clock.

Run `python manage.py test apps.inspections.test_concurrency` for 20 two-worker
races, duplicate requests, abandoned leases, late responses, retries and
independent runs. Workers use separate Django connections to a temporary
SQLite file, generated shoe photos, mocked storage and inspection results,
and a simulated clock. SQLite saves take the writer lock before reading
the checkpoint to avoid competing read-to-write lock upgrades. PostgreSQL
locking still needs separate verification.

### Authorized presell execution

`POST /inspeksi/<uuid:run_id>/lanjut/` is registered only in tests. It requires
CSRF protection and a separate `authorize_execution(user, run_id)` grant for
the seller, current revision and eligible deal state. Return `PresellExecutionAccess`
or `None`. Django checks the checkpoint from `load_run(access)` against that
scope and rechecks access before calling `load_original(access, evidence_id)`.

After authorizing execution, use `views.presell_execution_token(user, run_id, progress)`
with the restored checkpoint. Submit its opaque signature in exactly one
`execution_token` form field alongside CSRF protection. The signature covers
the actor, run, deal, revision, photos and complete inspection progress.
Every saved attempt, including a retryable failure, invalidates the old token.
An unchanged checkpoint permits another attempt once the lease and retry
rules allow it. A rollback may therefore require another provider call.

Each POST attempts at most one server-selected photo. A 204 means an attempt
was recorded or no work was due. Denied access returns 404. Missing, duplicate
or malformed tokens return 400. A mismatched token, stale checkpoint or lost
lease returns 409. Temporary infrastructure failures return 503. Reload saved
progress after a conflict or lost response before requesting more work.
Run `python manage.py test apps.inspections.test_execution_access apps.inspections.test_execution_replay`
offline.

### Saving a presell attempt

After authorizing the run, restore its checkpoint as `before` and execute
`resume_presell_inspection` outside the transaction. Pass the returned
`after` to `apps.inspections.services.save_presell_attempt(run, before, after)`.
Unchanged progress returns `None` without querying the database. For a new
attempt the service validates the record, rereads the run and rejects stale
progress. It saves the checkpoint and inserts one step through `run.steps`
in the same transaction. Either write failing rolls back both changes.
Use the returned step's `run` for the updated state or refresh the original
instance. A reserved run requires the matching `token` keyword argument.
Use `execute_presell_attempt` to reserve the run before calling Gemini.

Run `python manage.py test apps.inspections.test_services` for rollback and
retry tests with mocked inspection results and isolated tables.

### Presell inspection summary

Call `apps.inspections.agent.build_presell_summary(progress)` with a trusted
checkpoint for one authorized revision. Use `summary.model_dump_json()` to
serialize it. The builder reads active results without fetching photos,
calling Gemini or changing progress. Guided views follow capture order.
Optional close-ups appear separately. Pending retries appear in `retry` and
terminal errors in `failures`.

Each finding links one observation to its photo. Several photos may show
the same defect. An empty list makes no claim about unseen areas.
`ready_for_review` leaves approval to the participants.
Run `python manage.py test apps.inspections.test_summary` for offline examples.

### Aktivitas Agen

Call `apps.inspections.presentation.build_activity_timeline(progress, records)`
with a validated checkpoint and execution records for one authorized revision.
Entries follow execution sequence and only describe supplied attempts. Coverage
includes unchanged photos carried over from earlier revisions. Missing views
appear in the next action without creating activity. Retry times remain
timezone-aware. The Indonesian descriptions use fixed labels and omit raw
provider text. Evidence IDs and tool metadata stay internal to the entry
objects and are excluded from serialized output. Run
`python manage.py test apps.inspections.test_presentation` offline.

### Saved presell results

After authorizing the participant and revision, pass the run and step
`values()` rows to `apps.inspections.presentation.persisted_context` with
the expected `run_id`, `deal_id`, `revision_id`, ordered `photos` tuple and
`product_name`. Optional `photo_urls` maps evidence IDs to authorized display
URLs. The first available guided photo becomes the cover. Render the returned
context with `inspections/index.html`. Invalid rows raise `ValueError`.

The saved page, HTMX progress and cover photo routes are registered only in tests.
Each calls `authorize(user, run_id)` on every authenticated request. It must
check membership, role and revision visibility and return `PresellAccess`
or `None`. Only then may `load_rows(access)` read that run and its steps.
Active pages refresh every three seconds without advancing the inspection.
Denied access clears the results on the next refresh. Terminal pages stop polling.

To enable execution in tests, pass `authorize_execution` to both saved
views and include `lease_expires_at` in the run row. Only a seller with a
matching execution grant sees the form when a step is due and the lease
is free. A click starts automatic continuation in that page only. After
each POST the browser refreshes progress before submitting another signed
checkpoint. Django returns `WAIT` during a lease or retry delay, `READY` when
eligible and `STOP` on completion or loss of execution access. Reloading the
page requires a new click. An unchanged ready checkpoint pauses execution.
On a 409 conflict the affected tab refreshes progress and stops automatic
execution. A timeout, disconnect, aborted request or server error pauses
polling and keeps the last displayed results. A photo might already have
been saved even if the response was lost. Use **Muat ulang hasil** to read
the current checkpoint, then explicitly resume if a step is available.
Reconnecting alone never submits a photo. A 401, 403 or 404 clears the
inspection and photo preview from the page.

Run `python manage.py test apps.inspections.test_execution_controls` for
the Django checks. For optional mobile tests, install Playwright in the
development environment (`python -m pip install playwright`, then
`python -m playwright install chromium`) and build the inspection CSS.
Run `python manage.py test apps.inspections.browser_execution`. To use an
installed Edge browser instead of downloading Chromium, set
`$env:PLAYWRIGHT_CHANNEL="msedge"` in PowerShell. These tests route requests
through Django's test client with mocked permissions, storage and results.

Only `GET /inspeksi/<uuid:run_id>/foto/` requests a signed link. It validates
the saved rows and the server-selected guided `PresellAccess.cover_id` before
calling the mock signer. The redirect requires a matching run and photo,
the configured HTTPS storage host and at most 60 seconds of validity.
Revocation blocks new links. Issued links last until expiry, and downloaded
images may remain visible. **Muat ulang foto** retries a failed download
without restarting the inspection. Tests use a simulated clock and both
generated shoe photos, with no live storage requests.

Run `python manage.py test apps.inspections.test_results apps.inspections.test_access`
with Django test users, mocked permissions and temporary inspection tables.

### Postsell photo pairing

Call `apps.inspections.tools.pair_postsell_photos` with authorized server records
for one deal, its locked revision, the two current approvals and separate active
presell and postsell evidence. Each evidence record's `revision_id` identifies
the comparison baseline. Both participants must have approved that revision.
The seller's six guided views and optional details must match its photo references.
Buyer uploads are paired by angle in capture order. Close-ups stay separate.

`PAIRED` means both references exist. `MISSING_POSTSELL` identifies a delivery
view still needed. No images are read or damage assessed. Run
`python manage.py test apps.inspections.test_pairing` with mocked records.

### Local postsell photo quality

Call `apps.inspections.tools.check_postsell_quality(pairing, angle, load_image)`
with the authorized pairing above. The loader must recheck actor, deal, locked
revision and delivery evidence access before returning the original bytes.
`MISSING_POSTSELL` skips storage. Otherwise the tool reads one buyer photo.
Invalid, oversized, low-resolution or possibly blurry images require a retake
(`RETAKE_REQUIRED`). Exposure warnings remain advisory in `quality.issues`.
`READY_FOR_VISUAL_CHECK` leaves framing, angle and damage assessment pending.

A missing stored object returns `EVIDENCE_MISSING`. Temporary storage errors
return `EVIDENCE_UNAVAILABLE` for a later retry. Denied access raises
`PermissionDenied`. Run `python manage.py test apps.inspections.test_postsell_quality`
with generated shoes and mocked records and storage. No Gemini calls are made.

### Postsell visual coverage

Call `apps.inspections.agent.inspect_postsell_view(pairing, angle, load_image)`
directly with the same authorized inputs. It includes the local check and reads
at most one buyer original. Missing or locally rejected views return
`PostsellQuality` without contacting Gemini. Storage and provider failures
return `InspectionFailure`. Denied access still raises `PermissionDenied`.

One stateless request asks only for shoe visibility, observed angle and region
assessments. Django validates these against the requested angle. `PostsellView`
preserves the local result, report and function name. Its status is
`RETAKE_REQUIRED` or `READY_FOR_COMPARISON` for this angle only. Neither
outcome assesses damage. Run `python manage.py test apps.inspections.test_postsell_visual`
with generated photographs, mocked evidence, storage and Gemini function calls.

For delivery side views, Gemini compares the toe and heel of the same shoe
in the photo. A toe to the left of the heel means `left`, even if the shoe sits
on the right of the frame. If the sole is detached, use the upper to determine
direction. An uncertain direction should be reported as `unknown`. A missing
or partial region still takes priority over an uncertain or reversed side.

Run `python manage.py test apps.inspections.test_postsell_orientation` for the
offline orientation checks. Tests mirror the intact and damaged photographs
in memory. The application sends the original delivery bytes unchanged.
Mocked responses verify the request and Django decisions. Measuring direction
recognition requires a separate live evaluation.

### Postsell pair eligibility

Call `apps.inspections.agent.inspect_postsell_pair(pairing, angle, baseline, load_image)`
with an authorized pairing and the restored `PresellProgress` for its locked
revision. Django checks the deal, revision and approved photo references.
Only the selected angle needs sufficient coverage. The seller original is
never reloaded or replaced.

A missing buyer photo returns `MISSING_POSTSELL`. Otherwise, a missing or
rejected presell observation returns `INSUFFICIENT_BASELINE`. Both skip storage
and Gemini. A sufficient baseline allows one delivery check, returning
`POSTSELL_RETAKE_REQUIRED` or `COMPARABLE`. Only `COMPARABLE` confirms matching
coverage. No damage is classified. Inspection failures remain separate.

The result keeps the approved view summary, original known defect references
and any delivery check. Run `python manage.py test apps.inspections.test_pair_eligibility`
with mocked presell observations, storage and Gemini responses.

### Postsell comparison findings

Call `apps.inspections.tools.record_comparison_observations(pairing, eligibility, arguments)`
with the current authorized pairing, its server-produced `COMPARABLE` decision
and a `ComparisonReport` argument dictionary. Supply one observation per
required region. Django assigns the classification, Indonesian description
and both evidence IDs. Lighting differences and unclear details yield
`INSUFFICIENT_EVIDENCE`. Each finding applies only to its region.

For `APPROVED_DEFECT_VISIBLE`, supply the defect type and a zero-based
`known_defect_index` into the original `pairing.known_defects` tuple. The index
must match the seller photo, angle and type and may be used once per report.
Approved locations are free text, so a human must confirm the physical match.
Invalid arguments reject the entire report. This helper performs no I/O.

Run `python manage.py test apps.inspections.test_comparison` for offline checks
using both generated shoes and mocked observations.

### Two-photo Gemini comparison

Call `apps.inspections.tools.compare_photo_pair(pairing, eligibility, originals)`
with the same authorized inputs and a server-side mapping of evidence IDs to
original bytes. The caller must verify access and bind the correct bytes to each
ID. The tool checks eligibility and local quality before one stateless request.
The approved original goes first, followed by the delivery original. Only
approved defects for this view are included, with their original indexes.
The only allowed call is `record_comparison_observations`. Invalid inputs and
provider failures do not produce findings or trigger an automatic retry.

Run `python manage.py test apps.inspections.test_comparison_gemini` to verify
the SDK request and response handling offline with generated photographs.

### Authorized postsell comparison

Call `apps.inspections.agent.execute_postsell_comparison(eligibility, authorize=...,
load_original=...)` with a server-produced decision. Bind `authorize()` to the
authenticated actor and deal. Return fresh `ComparisonAccess` records in stable
order only while the buyer may inspect this delivered deal, otherwise return
`None`. The agent checks the buyer, locked revision, approvals and photo pair.
It rechecks access before the second read, before Gemini and before returning
findings. Denial or a changed grant raises `PermissionDenied`. An inconsistent
pair or stale decision raises `ValueError`.

`load_original(access, evidence_id)` must enforce access and return the verified
original bytes for that ID. One attempt reads each selected photo at most once
and makes at most one comparison request. It returns a `ComparisonResult` or
`InspectionFailure`. Unusable bytes return `EVIDENCE_INVALID`. No retry or write
is performed. Run `python manage.py test apps.inspections.test_comparison_execution`
with mocked permissions, storage and Gemini responses.

### Local inspection preview

With `DEBUG=True`, open <http://127.0.0.1:8000/inspeksi/pratinjau/> and use
**Data simulasi** to switch scenarios. The preview and its two generated
right-side photos are loopback-only. Angle drawings illustrate mock coverage.
**Aktivitas Agen** shows mock attempts on a fixed clock in WIB. Compare
`?scenario=retry` with `?scenario=recovered` to see the same failed attempt
followed by recovery at the retry deadline. Use `?scenario=uncertain` for a
finding that needs confirmation. Guidance is read-only and no live tools run.

After installing the pinned dependencies and rebuilding the inspection CSS,
choose **Mulai simulasi** on `ready`, `damage`, `retake`, `uncertain`, `recovered`
or `failed`. The preview loads HTMX locally from `django-htmx`. Each read-only
request replays the selected fixture up to one step. Updates run three seconds
apart, with a five-second retry gap in `recovered`. **Coba lagi** repeats a
failed request and **Ulangi simulasi** restarts playback from zero.

Run `python manage.py test apps.inspections.test_preview` to check access and rendering.

## Deployment

The Vercel build command in `vercel.json` runs `scripts/build-vercel.sh`
to generate all four stylesheets before Vercel runs Django's `collectstatic`.
For other hosts, run all four Tailwind commands in step 4 before `collectstatic`.
