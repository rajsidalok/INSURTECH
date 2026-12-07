#!/usr/bin/env bash
# One-time bootstrap for the INSURTECH practice platform.
# Run it ONCE in AWS CloudShell (in the browser), signed in as the account owner or an admin.
#
#   curl -sSLO https://raw.githubusercontent.com/rajsidalok/INSURTECH/main/bootstrap/bootstrap.sh
#   bash bootstrap.sh you@example.com
#
# It creates, idempotently (safe to re-run):
#   1. An S3 bucket for Terraform state (versioned, encrypted, private)
#   2. The GitHub Actions OIDC identity provider
#   3. An IAM role that only this GitHub repo can assume (no long-lived access keys anywhere)
#   4. A monthly AWS Budget with email alerts at 10/25/50/75% actual and 100% forecast
# and prints the GitHub repository variables to set.
set -euo pipefail

ALERT_EMAIL="${1:?usage: bash bootstrap.sh <alert-email>}"
GITHUB_REPO="${GITHUB_REPO:-rajsidalok/INSURTECH}"   # owner/repo, case-sensitive
REGION="${AWS_REGION:-ap-southeast-2}"   # CloudShell sets AWS_REGION to the console region
PROJECT="insurtech"
BUDGET_USD="${BUDGET_USD:-100}"
ROLE_NAME="${PROJECT}-github-deploy"

ACCOUNT_ID="$(aws sts get-caller-identity --query Account --output text)"
STATE_BUCKET="${PROJECT}-tfstate-${ACCOUNT_ID}-${REGION}"
OIDC_HOST="token.actions.githubusercontent.com"
OIDC_ARN="arn:aws:iam::${ACCOUNT_ID}:oidc-provider/${OIDC_HOST}"

echo "Account ${ACCOUNT_ID}, region ${REGION}, repo ${GITHUB_REPO}"

# 1. Terraform state bucket ------------------------------------------------------------
if aws s3api head-bucket --bucket "${STATE_BUCKET}" 2>/dev/null; then
  echo "State bucket exists: ${STATE_BUCKET}"
else
  if [[ "${REGION}" == "us-east-1" ]]; then
    aws s3api create-bucket --bucket "${STATE_BUCKET}" --region "${REGION}" >/dev/null
  else
    aws s3api create-bucket --bucket "${STATE_BUCKET}" --region "${REGION}" \
      --create-bucket-configuration "LocationConstraint=${REGION}" >/dev/null
  fi
  echo "Created state bucket: ${STATE_BUCKET}"
fi
aws s3api put-bucket-versioning --bucket "${STATE_BUCKET}" \
  --versioning-configuration Status=Enabled
aws s3api put-public-access-block --bucket "${STATE_BUCKET}" \
  --public-access-block-configuration \
  BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
aws s3api put-bucket-encryption --bucket "${STATE_BUCKET}" \
  --server-side-encryption-configuration \
  '{"Rules":[{"ApplyServerSideEncryptionByDefault":{"SSEAlgorithm":"AES256"}}]}'

# 2. GitHub OIDC provider ----------------------------------------------------------------
if aws iam get-open-id-connect-provider --open-id-connect-provider-arn "${OIDC_ARN}" >/dev/null 2>&1; then
  echo "OIDC provider exists"
else
  # AWS no longer validates this thumbprint for GitHub, but the API still accepts/expects one.
  aws iam create-open-id-connect-provider \
    --url "https://${OIDC_HOST}" \
    --client-id-list sts.amazonaws.com \
    --thumbprint-list 6938fd4d98bab03faadb97b34396831e3780aea1 >/dev/null
  echo "Created OIDC provider"
fi

# 3. Deploy role, assumable only by workflows in this repo ------------------------------
TRUST_POLICY="$(cat <<JSON
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Principal": {"Federated": "${OIDC_ARN}"},
    "Action": "sts:AssumeRoleWithWebIdentity",
    "Condition": {
      "StringEquals": {"${OIDC_HOST}:aud": "sts.amazonaws.com"},
      "StringLike":   {"${OIDC_HOST}:sub": "repo:${GITHUB_REPO}:*"}
    }
  }]
}
JSON
)"
if aws iam get-role --role-name "${ROLE_NAME}" >/dev/null 2>&1; then
  aws iam update-assume-role-policy --role-name "${ROLE_NAME}" --policy-document "${TRUST_POLICY}"
  echo "Updated role trust policy: ${ROLE_NAME}"
else
  aws iam create-role --role-name "${ROLE_NAME}" \
    --assume-role-policy-document "${TRUST_POLICY}" \
    --max-session-duration 14400 \
    --tags "Key=project,Value=${PROJECT}" >/dev/null
  echo "Created role: ${ROLE_NAME}"
fi
# Practice-account shortcut: admin rights for Terraform. In a company this would be a scoped
# policy plus a permissions boundary (see docs/architecture.md, "Security").
aws iam attach-role-policy --role-name "${ROLE_NAME}" \
  --policy-arn arn:aws:iam::aws:policy/AdministratorAccess

# 4. Budget with email alerts --------------------------------------------------------------
BUDGET_NAME="${PROJECT}-monthly"
if aws budgets describe-budget --account-id "${ACCOUNT_ID}" --budget-name "${BUDGET_NAME}" >/dev/null 2>&1; then
  echo "Budget exists: ${BUDGET_NAME}"
else
  subscriber="{\"SubscriptionType\":\"EMAIL\",\"Address\":\"${ALERT_EMAIL}\"}"
  notifs=""
  for pct in 10 25 50 75; do
    notifs+="{\"Notification\":{\"NotificationType\":\"ACTUAL\",\"ComparisonOperator\":\"GREATER_THAN\",\"Threshold\":${pct},\"ThresholdType\":\"PERCENTAGE\"},\"Subscribers\":[${subscriber}]},"
  done
  notifs+="{\"Notification\":{\"NotificationType\":\"FORECASTED\",\"ComparisonOperator\":\"GREATER_THAN\",\"Threshold\":100,\"ThresholdType\":\"PERCENTAGE\"},\"Subscribers\":[${subscriber}]}"
  aws budgets create-budget --account-id "${ACCOUNT_ID}" \
    --budget "{\"BudgetName\":\"${BUDGET_NAME}\",\"BudgetLimit\":{\"Amount\":\"${BUDGET_USD}\",\"Unit\":\"USD\"},\"TimeUnit\":\"MONTHLY\",\"BudgetType\":\"COST\"}" \
    --notifications-with-subscribers "[${notifs}]"
  echo "Created budget ${BUDGET_NAME} (\$${BUDGET_USD}/month), alerts to ${ALERT_EMAIL}"
fi

ROLE_ARN="$(aws iam get-role --role-name "${ROLE_NAME}" --query Role.Arn --output text)"
cat <<OUT

Bootstrap complete. In GitHub, open the repo: Settings > Secrets and variables > Actions >
"Variables" tab, and add these repository variables:

  AWS_ROLE_ARN     = ${ROLE_ARN}
  AWS_REGION       = ${REGION}
  TF_STATE_BUCKET  = ${STATE_BUCKET}
  ALERT_EMAIL      = ${ALERT_EMAIL}

Then run the "deploy-platform" workflow from the Actions tab.
OUT
