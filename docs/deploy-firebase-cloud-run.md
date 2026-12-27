# Deploy Applyr on Firebase + Cloud Run (free)

The app ends up at one address, `https://YOUR_PROJECT_ID.web.app`:

- **Firebase Hosting** serves the React frontend and forwards every `/api/...` request to the backend.
- **Cloud Run** runs the Flask backend from `Dockerfile.backend`.
- **Neon** stays the database, and Applyr's own **Google sign-in** stays the login. Nothing moves.
- **Scheduled discovery** keeps running on GitHub Actions (`.github/workflows/scheduled-discovery.yml`).

After the one-time setup below, every push to `main` deploys both parts
automatically (`.github/workflows/deploy-firebase-cloud-run.yml`).

## How it stays at ₹0

| Piece | Free allowance (per month) | What keeps Applyr inside it |
|---|---|---|
| Cloud Run | 2 million requests, 180,000 vCPU-seconds, 360,000 GiB-seconds (request-based billing, us-central1) | CPU only while a request is open, at most 1 instance, sleeps when idle |
| Artifact Registry (the backend image) | 0.5 GB of storage | Keeps only the newest image (about 400 MB). Each pull request that changes the image reports its size |
| Firebase Hosting | 10 GB of storage, 10 GB of traffic | The frontend is a few MB |
| Neon | 1 GB of storage per project, 100 compute-hours | Unchanged |

Google needs a card on file before Cloud Run will run. With these limits, one
person's daily use stays well inside the free allowances. Google has no hard
spending cap, so set the budget alert in step 1: it emails you if anything
ever costs money.

**Two things to know:**
- **The first visit after about 15 idle minutes is slower.** The backend has to start up again. That takes seconds, not Render's minute.
- **Keep Applyr open in a tab while a discovery run you started is running.** Cloud Run gives the backend CPU only while a page is connected to it. The run page holds that connection open. Scheduled runs on GitHub Actions don't need this.

## 1. Create the project and turn on billing

1. Go to <https://console.firebase.google.com> and click **Create a project**.
   - If your Google sign-in (`GOOGLE_CLIENT_ID`) lives in an existing Google Cloud project, you can pick that project here instead.
   - Note the **project ID**. It looks like `applyr-1a2b3`.
2. In the project, open **Upgrade** (bottom left) and choose the **Blaze** plan. Add your card. Blaze keeps the free allowances; you pay only past them.
3. Set a budget alert at <https://console.cloud.google.com/billing>:
   - Choose **Budgets & alerts**, then **Create budget**.
   - Pick this project and set the amount to ₹10.
   - Keep the alert emails on. They're how you'll know if something ever starts costing money.
4. In the Firebase console, go to **Build**, then **Hosting**, then **Get started**. Click through the steps without running the commands it shows; the GitHub workflow does that part.

## 2. Pick the region (match Neon)

Every page waits on the database, so run the backend near Neon. Open the
[Neon console](https://console.neon.tech) and look at the region on your project:

| Neon region | Cloud Run region |
|---|---|
| AWS US East (N. Virginia), `us-east-1` | `us-east4` |
| AWS US East (Ohio), `us-east-2` | `us-east5` |
| AWS US West (Oregon), `us-west-2` | `us-west1` |
| AWS Europe (Frankfurt), `eu-central-1` | `europe-west3` |
| AWS Asia Pacific (Singapore), `ap-southeast-1` | `asia-southeast1` |
| Not sure | `us-central1` (the default) |

Some regions are priced higher and get a somewhat smaller free allowance.
Check the [Cloud Run pricing page](https://cloud.google.com/run/pricing).
That's still plenty for one person.

## 3. Run the setup script in Cloud Shell

Open <https://shell.cloud.google.com>. It's a terminal in your browser, already
signed in, with nothing to install. Then run:

```bash
git clone https://github.com/devashish588/Applyr.git
cd Applyr
bash scripts/gcp/setup_firebase_cloud_run.sh YOUR_PROJECT_ID YOUR_REGION
```

The script:
- turns on the APIs the deploy uses
- creates the image store, set to keep only the newest image
- creates a deploy account that only GitHub Actions in this repo can use (no keys stored anywhere)

At the end it prints five values for the next step.

## 4. Add GitHub variables and secrets

In the repo, go to **Settings**, then **Secrets and variables**, then **Actions**.

**Variables tab:** add the five values the script printed: `GCP_PROJECT_ID`, `GCP_REGION`, `GCP_WIF_PROVIDER`, `GCP_DEPLOY_SA` and `PUBLIC_URL`.

**Secrets tab:** the scheduled discovery workflow uses the same secrets, so some may already be there.

| Secret | Needed | Where it comes from |
|---|---|---|
| `DATABASE_URL` | yes | Neon connection string |
| `SECRET_KEY` | yes | If you already have saved AI keys, copy the value Render uses: they were encrypted with it. Otherwise any long random string. |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | yes | Your Google sign-in OAuth client |
| `TAVILY_API_KEY` | recommended | Search-based job sources |
| `GROQ_API_KEY`, `OPENROUTER_API_KEY`, `GEMINI_API_KEY` | optional | Server-wide AI keys (you can also save your own in Settings) |
| `HUNTER_API_KEY`, `APOLLO_API_KEY`, `RESEND_API_KEY`, `SCRAPINGBEE_API_KEY` | optional | Only if you use them |

To tune memory, add a `CLOUD_RUN_MEMORY` variable such as `2Gi`. The default is `1Gi`.
More memory uses the free allowance twice as fast, so raise it only if the
Cloud Run logs show the backend running out.

## 5. Let Google sign-in use the new address

In <https://console.cloud.google.com/apis/credentials>, open your OAuth 2.0 client.

- Under **Authorized JavaScript origins**, add `https://YOUR_PROJECT_ID.web.app`.
- Under **Authorized redirect URIs**, add:
  - `https://YOUR_PROJECT_ID.web.app/api/auth/callback`
  - `https://YOUR_PROJECT_ID.web.app/api/gmail/callback`

## 6. Deploy

In the repo, go to **Actions**, then **Deploy (Firebase + Cloud Run)**, then
**Run workflow**. Later pushes to `main` deploy by themselves.

The last step checks `https://YOUR_PROJECT_ID.web.app/api/healthz`. When it
passes, open the site and sign in.

When the new site works, you can suspend the Render services from the Render
dashboard.

## Not covered yet
- **Gmail sending** reads `email_module/credentials.json`, which isn't in the image. On Cloud Run, Settings shows Gmail as not set up until that file is supplied another way.
- **Uploaded files** are kept on the server's disk only until the backend next sleeps. What Applyr parses from them is saved in Neon.

## Changing the region later

1. Run the setup script again with the new region.
2. Change the `GCP_REGION` variable.
3. Deploy.
4. Delete the old service in the Cloud Run console.
