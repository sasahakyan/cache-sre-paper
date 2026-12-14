#!/usr/bin/env bash
# Build both images on Cloud Build and print the tag to pass to Terraform:
#   scripts/build.sh            # tag = short git sha (+ -dirty)
#   scripts/build.sh v3         # explicit tag
set -euo pipefail
cd "$(dirname "$0")/.."

PROJECT=cache-sre-paper
REGION=europe-west1
AR="$REGION-docker.pkg.dev/$PROJECT/cachelab"
TAG="${1:-$(git rev-parse --short HEAD 2>/dev/null || echo dev)$(git diff --quiet 2>/dev/null || echo -dirty)}"

uv export --frozen --no-dev --extra loadgen --no-emit-project --no-hashes -o requirements.lock -q
uv run python grafana/make_dashboard.py

gcloud builds submit . \
  --project "$PROJECT" --region "$REGION" \
  --config cloudbuild.yaml \
  --substitutions "_AR=$AR,_TAG=$TAG" \
  --service-account "projects/$PROJECT/serviceAccounts/cachelab-build@$PROJECT.iam.gserviceaccount.com" \
  --gcs-source-staging-dir "gs://$PROJECT-build/source"

echo "built $AR/{cachelab,grafana}:$TAG"
echo "next: (cd infra/main && terraform apply -var testbed=true -var image_tag=$TAG)"
