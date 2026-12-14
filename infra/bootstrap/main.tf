# Stage 0: the GCP project itself, its billing link, a budget, and the bucket
# that holds Terraform state for every later stage (including this one, once
# migrated: see README).

terraform {
  required_version = ">= 1.10"
  required_providers {
    google = { source = "hashicorp/google", version = "~> 6.50" }
  }
  backend "gcs" {
    bucket = "cache-sre-paper-tfstate"
    prefix = "bootstrap"
  }
}

provider "google" {
  region = var.region
}

# The Budgets API refuses calls without a quota project, so budget calls are
# billed to the new project itself.
provider "google" {
  alias                 = "billed"
  region                = var.region
  user_project_override = true
  billing_project       = var.project_id
}

resource "google_project" "this" {
  project_id          = var.project_id
  name                = "Cache SRE Paper"
  org_id              = var.org_id
  billing_account     = var.billing_account
  auto_create_network = false
  labels              = { purpose = "ysu-course-paper" }
}

locals {
  bootstrap_services = [
    "serviceusage.googleapis.com",
    "cloudresourcemanager.googleapis.com",
    "cloudbilling.googleapis.com",
    "billingbudgets.googleapis.com",
    "storage.googleapis.com",
    "iam.googleapis.com",
  ]
}

resource "google_project_service" "bootstrap" {
  for_each           = toset(local.bootstrap_services)
  project            = google_project.this.project_id
  service            = each.value
  disable_on_destroy = false
}

resource "google_storage_bucket" "tfstate" {
  project                     = google_project.this.project_id
  name                        = "${var.project_id}-tfstate"
  location                    = var.region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  versioning {
    enabled = true
  }
  lifecycle_rule {
    condition {
      num_newer_versions = 20
    }
    action {
      type = "Delete"
    }
  }
  depends_on = [google_project_service.bootstrap]
}

resource "google_billing_budget" "project" {
  provider        = google.billed
  billing_account = var.billing_account
  display_name    = "${var.project_id} monthly"

  budget_filter {
    projects = ["projects/${google_project.this.number}"]
  }

  amount {
    specified_amount {
      currency_code = "USD"
      units         = tostring(var.budget_usd)
    }
  }

  dynamic "threshold_rules" {
    for_each = [0.5, 0.9, 1.0]
    content {
      threshold_percent = threshold_rules.value
    }
  }
  threshold_rules {
    threshold_percent = 1.0
    spend_basis       = "FORECASTED_SPEND"
  }

  depends_on = [google_project_service.bootstrap]
}
