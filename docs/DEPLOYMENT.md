# Deployment checklist (Q9, D29)

This takes the platform off the local emulators and onto a real Firebase
project, so the app opens from any device and the data shows in the Firebase
console. The pilot needs it, because students cannot sign in to a laptop, and
NFR6 needs it, because uptime is measured on the deployed backend.

Each step says who does it.

* **[You]** Console work, billing and secrets. These need your Google
  account, and API keys are never pasted into a chat.
* **[Claude]** Code and config in this repository.
* **[Either]** Terminal commands. Claude can run them once your `firebase`
  and `gcloud` sign ins exist on the machine.

## The target

| Part | Service | Region |
|---|---|---|
| Database and sign in | Firebase project: Firestore (Native mode) and Authentication | Firestore in `me-west1`, Tel Aviv |
| Backend (FastAPI) | Cloud Run, in the same Google Cloud project | `me-west1` |
| Frontend (Next.js) | Firebase App Hosting, building from GitHub | `europe-west4`, Netherlands |
| Uptime (NFR6) | Cloud Monitoring uptime check on `/health` | global |

Firestore sits in Israel because it holds the students' data. App Hosting has
no Israel region yet. The frontend stores no data, so the nearest available
region is fine for it. Vercel would also work for the frontend. App Hosting
is suggested because then everything has one console and one bill.

---

## 0. Gates before real people use it

Infrastructure can be built before these are cleared. Nobody outside the
team gets an account until they are.

- [ ] **Q5, account provisioning, decided.** How the teacher and student
  accounts are created. `backend/scripts/seed_users.py` refuses to run
  outside the emulators on purpose and must not be reused for real accounts.
- [ ] **NFR5 consent and anonymization checklist signed by the advisor.**
  Once students use it, the database holds real data about minors.
- [ ] **Q19, the critic model.** gpt-4o is retired on 2027-01-14 and
  generation fails at the critic stage after that date.
- [ ] **Q15 and Q8** do not block deployment. They do decide what the pilot
  can claim, see docs/OPEN_QUESTIONS.md.

## 1. Code to add first [Claude]

- [x] **Pin the backend dependencies (D30).** `backend/requirements.lock`
  holds the exact tested versions, and CI, the image and local venvs install
  from it on Python 3.13. The first CI run on 3.13 happens on the next push.
- [x] **A backend `Dockerfile` at the repository root, with `.dockerignore`
  and `.gcloudignore`.** It is built from the root rather than from
  `backend/`, because the backend reads the gold standard units through a
  path three folders up (`backend/app/core/memory_bank.py:58`,
  `backend/app/evaluation/scoring.py:61`). An image of `backend/` alone would
  lose the cold start exemplars and the ROUGE-L reference without any error.
  `.gcloudignore` limits the upload to the image inputs, so `backend/.env`
  never leaves the machine. Not yet built for real: there is no Docker on the
  development machine, so the first build is the one Cloud Build runs in
  step 4. The layout itself was checked by running the backend from a copy of
  exactly the files the image receives.
- [x] **`frontend/apphosting.yaml`** with the environment in step 5. Its
  `REPLACE_` values are filled in once the project exists.
- [ ] **A provisioning script for real accounts, after Q5 is decided.** It
  sets the `role` and `schoolKey` custom claims and writes the `users` and
  `schools` documents, the same shape `seed_users.py` writes in the emulator.
- [ ] Merge all of this into `main`, because App Hosting builds from `main`.

## 2. Firebase project [You]

Done on 2026-12-07, apart from the budget alert. The billing account is a
Google Cloud free trial that ends on 2027-03-08. Upgrade it to a paid account
before then, or every service stops, and add the budget alert at the same
time. The pilot and the NFR6 window must not run past that date on the trial.

- [x] In the Firebase console, create a project. Its ID is permanent and
  appears in URLs, so choose it with care (for example
  `enrichment-platform-pilot`). Google Analytics is not needed. Leaving it
  off means one less place student activity is recorded.
- [ ] Upgrade to the **Blaze** plan. Cloud Run and App Hosting need a billing
  account. In Google Cloud Billing, add a **budget alert** at once. The
  model calls are billed by Anthropic and OpenAI, not here.
- [x] **Firestore:** create the database in Native mode, location
  **`me-west1`**, starting in production mode. The location cannot be
  changed later.
- [x] **Authentication:** enable the **Email/Password** provider. Anyone who
  creates an account by other means gets nothing: the rules read the role
  from the `users` document, which only provisioning writes, and the backend
  answers 403 without a role.
- [x] **Project settings, Your apps:** register a web app and keep its
  `apiKey`, `authDomain` and `projectId` for step 5. The web `apiKey` is a
  public identifier, not a secret.

## 3. Rules and indexes [Either]

```bash
firebase login
cd firebase
firebase deploy --only firestore:rules,firestore:indexes --project <PROJECT_ID>
```

- [x] In the console, **Firestore, Indexes**, wait until all seven indexes
  read Enabled. That includes the vector index on `feedbackMemoryBank`,
  which the memory bank (FR6) needs. Building takes a few minutes.
- [ ] If the vector index is missing, create it directly:

  ```bash
  gcloud firestore indexes composite create --project=<PROJECT_ID> \
    --collection-group=feedbackMemoryBank --query-scope=COLLECTION \
    --field-config=field-path=adaptedContextVector,vector-config='{"dimension":"1536","flat":"{}"}'
  ```

  The dimension must match `embedding_dimensions` in
  `backend/app/config.py` (D3).

## 4. Backend on Cloud Run

Deployed on 2026-12-07 to `me-west1`. The health check waits for the
`/health` route to reach `main`.

- [x] **[You]** Install the Google Cloud CLI if needed, then
  `gcloud auth login` and `gcloud config set project <PROJECT_ID>`.
- [x] **[Either]** Enable the services:

  ```bash
  gcloud services enable run.googleapis.com artifactregistry.googleapis.com \
    cloudbuild.googleapis.com secretmanager.googleapis.com
  ```

- [x] **[You]** Store the model keys in Secret Manager. Each command reads
  the key from what you type, so it never lands in shell history or a file:

  ```bash
  printf "Anthropic key: " && read -s KEY && printf %s "$KEY" | \
    gcloud secrets create anthropic-api-key --data-file=- && unset KEY
  printf "OpenAI key: " && read -s KEY && printf %s "$KEY" | \
    gcloud secrets create openai-api-key --data-file=- && unset KEY
  ```

  If the Anthropic key needs a workspace, store `anthropic-workspace-id` the
  same way, and add
  `ANTHROPIC_WORKSPACE_ID=anthropic-workspace-id:latest` to `--set-secrets`
  below.

  The secret names are not the variable names. `--set-secrets` maps each
  secret to the variable the backend reads, for example `anthropic-api-key`
  becomes `ANTHROPIC_API_KEY`. Pasting each value in the Google Cloud
  console, **Security, Secret Manager, Create secret**, works as well.
- [x] **[Either]** Give the backend its own service account with only what
  it needs:

  ```bash
  gcloud iam service-accounts create enrichment-backend
  SA=enrichment-backend@<PROJECT_ID>.iam.gserviceaccount.com
  gcloud projects add-iam-policy-binding <PROJECT_ID> --member=serviceAccount:$SA --role=roles/datastore.user
  gcloud projects add-iam-policy-binding <PROJECT_ID> --member=serviceAccount:$SA --role=roles/secretmanager.secretAccessor
  ```

- [x] **[Either]** Deploy from the repository root:

  ```bash
  gcloud run deploy enrichment-backend --source . --region me-west1 \
    --service-account $SA --allow-unauthenticated \
    --timeout 960 --min-instances 0 --max-instances 3 --memory 1Gi \
    --set-env-vars USE_FIRESTORE_EMULATOR=false,FIREBASE_PROJECT_ID=<PROJECT_ID>,FRONTEND_ORIGIN=https://placeholder.invalid \
    --set-secrets ANTHROPIC_API_KEY=anthropic-api-key:latest,OPENAI_API_KEY=openai-api-key:latest
  ```

  Why each setting:

  | Setting | Reason |
  |---|---|
  | `--allow-unauthenticated` | The browser calls the backend directly. Every API route checks the Firebase token itself (NFR4). Open without a token are `/health` and FastAPI's generated `/docs`, which describe the API but return no data. |
  | `--timeout 960` | Generation has a 900 second budget (NFR2b, D13), after which the backend answers 504 itself. Cloud Run's default of 300 seconds would cut it off first. |
  | `--min-instances 0` | Nothing is billed while nobody uses it. Raise it to 1 before the pilot and the NFR6 window (below), because a cold start inside a tutor turn would eat the 15 second budget (NFR2a). |
  | `--max-instances 3` | A cost ceiling. |
  | `--memory 1Gi` | A starting point. Raise it if the logs show memory kills. |
  | `FRONTEND_ORIGIN` | The one origin CORS allows. It gets the real address in step 5. |

- [ ] **[Either]** Check it answers: `curl https://<BACKEND_URL>/health`
  returns `{"status":"ok"}`. Use `/health`, not `/healthz`. Cloud Run
  reserves paths ending in z, so `/healthz` gets Google's own 404 page and
  never reaches the app. A route without a token answers 422, and one with a
  bad token 401.
- [ ] **[Either]** Before the pilot and the NFR6 window:
  `gcloud run services update enrichment-backend --region me-west1 --min-instances 1`.

The default CPU setting (CPU only while a request runs) is right for now.
The one task that runs after a response, BERTScore, skips itself because the
package is not installed. If BERTScore is ever installed, switch to
instance based billing (`--no-cpu-throttling`) and raise the memory by a few
gigabytes, or it will stall after each generation.

## 5. Frontend on App Hosting

- [x] **[You]** Firebase console, **App Hosting**, create a backend.
  Connect the GitHub repository, root directory `frontend`, live branch
  `main`, region `europe-west4`. Pick the **Node 22** runtime, the version
  the app runs on locally (CI tests on Node 20). Leave the console's
  environment variables and secrets empty, `apphosting.yaml` holds them,
  and associate the web app from step 2.
- [x] **[Either]** Fill in the `REPLACE_` values in `frontend/apphosting.yaml`
  and merge to `main`. The
  `NEXT_PUBLIC_` values are compiled into the pages at build time, so
  changing one needs a new rollout, not just a restart.

  | Variable | Value |
  |---|---|
  | `NEXT_PUBLIC_FIREBASE_API_KEY` | from step 2 |
  | `NEXT_PUBLIC_FIREBASE_AUTH_DOMAIN` | from step 2 |
  | `NEXT_PUBLIC_FIREBASE_PROJECT_ID` | `<PROJECT_ID>` |
  | `NEXT_PUBLIC_USE_EMULATORS` | `false` |
  | `NEXT_PUBLIC_BACKEND_ORIGIN` | the Cloud Run URL. Generation runs for minutes and must not go through the Next.js proxy, which gives up at 30 seconds |
  | `BACKEND_URL` | the Cloud Run URL, for the proxy path |

- [ ] **[You]** Every push to `main` now deploys the frontend. From here on,
  merge to `main` only what should go live.
- [ ] **[You]** Authentication, **Settings, Authorized domains:** make sure
  the `hosted.app` address is listed. Sign in fails from an unlisted domain.
- [ ] **[Either]** Point CORS at the real frontend. Use the exact address,
  with no trailing slash:

  ```bash
  gcloud run services update enrichment-backend --region me-west1 \
    --update-env-vars FRONTEND_ORIGIN=https://<FRONTEND_ADDRESS>
  ```

## 6. Data [Either]

Scripts run from a laptop against the real project use your own Google
sign in and override the local `.env` with environment variables:

```bash
gcloud auth application-default login
cd backend
export USE_FIRESTORE_EMULATOR=false FIREBASE_PROJECT_ID=<PROJECT_ID>
```

- [ ] **Accounts and the school:** run the provisioning script from step 1
  (after Q5).
- [ ] **Memory bank cold start**, once. It embeds the gold standard units as
  style examples (one OpenAI embedding call) and does nothing if the bank
  already has records:

  ```bash
  .venv/bin/python -c "import asyncio; from app.core import memory_bank; print(asyncio.run(memory_bank.seed_cold_start()))"
  ```

## 7. Smoke test [Either]

Use team test accounts, not pilot accounts.

- [ ] Run section 3 of docs/DEMO_SCRIPT.md against the deployed address. One
  generation, one edit, one publish, a few tutor turns, analytics. These
  are paid model calls, the same as locally.
- [ ] Open the data in the Firebase console, **Firestore**, and confirm the
  module, exercises, solutions, assignment, telemetry and tutor turns are
  there.
- [ ] Delete the test accounts and their data before the pilot starts, so
  pilot figures contain pilot data only. The emulator wiped itself on every
  restart. This database does not.

## 8. Uptime monitoring for NFR6 [Either]

- [ ] Cloud Monitoring, **Uptime checks**: an HTTPS check on
  `https://<BACKEND_URL>/health` every minute, from several regions, with
  an alert by email.
- [ ] Note the start and end of the measurement window. NFR6's verdict in
  Step 5.7 is computed over that window, with this method written next to it
  (Q9 decided the method, D29).

## 9. When the pilot ends

- [ ] Set `--min-instances 0`, or delete the Cloud Run service.
- [ ] Handle pilot data as the consent terms say: export what the evaluation
  needs in anonymized form, then delete the rest.
- [ ] Deleting the whole Firebase project removes everything, including the
  frontend and the backend.
