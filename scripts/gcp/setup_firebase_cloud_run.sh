#!/usr/bin/env bash
# One-time Google Cloud setup for deploying Applyr to Firebase Hosting + Cloud Run.
# Run it in Google Cloud Shell (https://shell.cloud.google.com), which has gcloud
# ready and signed in:
#
#   bash scripts/gcp/setup_firebase_cloud_run.sh YOUR_PROJECT_ID [REGION] [GITHUB_REPO]
#
# It is safe to run again. It creates only free-tier things:
#   - turns on the APIs the deploy uses
#   - an Artifact Registry repo for the backend image that keeps only the
#     newest version (storage is free up to 0.5 GB and the image is ~400 MB)
#   - a deploy service account, and Workload Identity Federation so GitHub
#     Actions in this one repo can deploy without any stored key
# At the end it prints the values to add as GitHub repository variables.
set -euo pipefail

PROJECT_ID="${1:?usage: setup_firebase_cloud_run.sh PROJECT_ID [REGION] [GITHUB_REPO]}"
REGION="${2:-us-central1}"
GITHUB_REPO="${3:-devashish588/Applyr}"
AR_REPO="applyr"
SA_NAME="applyr-deployer"
SA_EMAIL="${SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
POOL="github"
PROVIDER="applyr"

echo "==> Project ${PROJECT_ID}, region ${REGION}, repo ${GITHUB_REPO}"
gcloud config set project "${PROJECT_ID}" >/dev/null

echo "==> Turning on APIs"
gcloud services enable \
  run.googleapis.com artifactregistry.googleapis.com iam.googleapis.com \
  iamcredentials.googleapis.com sts.googleapis.com cloudresourcemanager.googleapis.com \
  firebase.googleapis.com firebasehosting.googleapis.com

echo "==> Artifact Registry repo '${AR_REPO}' (keeps only the newest image)"
if ! gcloud artifacts repositories describe "${AR_REPO}" --location="${REGION}" >/dev/null 2>&1; then
  gcloud artifacts repositories create "${AR_REPO}" --repository-format=docker \
    --location="${REGION}" --description="Applyr backend images"
fi
# One image is ~400 MB of the 512 MB free. Two images that differ in their
# package layer (after a requirements.txt change) would go over, so keep only
# the newest. Older ones go once they're a day old, so a deploy in progress
# never loses the image it's using.
POLICY_FILE="$(mktemp)"
cat >"${POLICY_FILE}" <<'JSON'
[
  {"name": "keep-newest", "action": {"type": "Keep"}, "mostRecentVersions": {"keepCount": 1}},
  {"name": "delete-older", "action": {"type": "Delete"}, "condition": {"tagState": "any", "olderThan": "1d"}}
]
JSON
gcloud artifacts repositories set-cleanup-policies "${AR_REPO}" --location="${REGION}" \
  --policy="${POLICY_FILE}" --no-dry-run >/dev/null
rm -f "${POLICY_FILE}"

echo "==> Deploy service account ${SA_EMAIL}"
if ! gcloud iam service-accounts describe "${SA_EMAIL}" >/dev/null 2>&1; then
  gcloud iam service-accounts create "${SA_NAME}" --display-name="Applyr GitHub deploys"
fi
for role in roles/run.admin roles/artifactregistry.writer roles/iam.serviceAccountUser \
            roles/firebasehosting.admin roles/serviceusage.apiKeysViewer \
            roles/serviceusage.serviceUsageConsumer; do
  gcloud projects add-iam-policy-binding "${PROJECT_ID}" --member="serviceAccount:${SA_EMAIL}" \
    --role="${role}" --condition=None >/dev/null
done

echo "==> Workload Identity Federation for ${GITHUB_REPO} only"
if ! gcloud iam workload-identity-pools describe "${POOL}" --location=global >/dev/null 2>&1; then
  gcloud iam workload-identity-pools create "${POOL}" --location=global --display-name="GitHub Actions"
fi
if ! gcloud iam workload-identity-pools providers describe "${PROVIDER}" --location=global \
     --workload-identity-pool="${POOL}" >/dev/null 2>&1; then
  gcloud iam workload-identity-pools providers create-oidc "${PROVIDER}" --location=global \
    --workload-identity-pool="${POOL}" --display-name="Applyr repo" \
    --issuer-uri="https://token.actions.githubusercontent.com" \
    --attribute-mapping="google.subject=assertion.sub,attribute.repository=assertion.repository" \
    --attribute-condition="assertion.repository == '${GITHUB_REPO}'"
fi
POOL_NAME="$(gcloud iam workload-identity-pools describe "${POOL}" --location=global --format='value(name)')"
gcloud iam service-accounts add-iam-policy-binding "${SA_EMAIL}" \
  --role=roles/iam.workloadIdentityUser \
  --member="principalSet://iam.googleapis.com/${POOL_NAME}/attribute.repository/${GITHUB_REPO}" >/dev/null
PROVIDER_NAME="$(gcloud iam workload-identity-pools providers describe "${PROVIDER}" --location=global \
  --workload-identity-pool="${POOL}" --format='value(name)')"

cat <<EOF

Done. Add these as GitHub repository VARIABLES (Settings > Secrets and variables >
Actions > Variables tab). They are not secret.

  GCP_PROJECT_ID    ${PROJECT_ID}
  GCP_REGION        ${REGION}
  GCP_WIF_PROVIDER  ${PROVIDER_NAME}
  GCP_DEPLOY_SA     ${SA_EMAIL}
  PUBLIC_URL        https://${PROJECT_ID}.web.app

Then follow the rest of docs/deploy-firebase-cloud-run.md.
EOF
