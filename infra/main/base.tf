locals {
  services = [
    "compute.googleapis.com",
    "servicenetworking.googleapis.com",
    "redis.googleapis.com",
    "sqladmin.googleapis.com",
    "run.googleapis.com",
    "artifactregistry.googleapis.com",
    "cloudbuild.googleapis.com",
    "secretmanager.googleapis.com",
    "monitoring.googleapis.com",
    "logging.googleapis.com",
    "iam.googleapis.com",
  ]
  ar_path = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.images.repository_id}"
}

resource "google_project_service" "svc" {
  for_each           = toset(local.services)
  service            = each.value
  disable_on_destroy = false
}

# ---------------- Network ----------------
resource "google_compute_network" "vpc" {
  name                    = "cachelab"
  auto_create_subnetworks = false
  depends_on              = [google_project_service.svc]
}

resource "google_compute_subnetwork" "run" {
  name                     = "cachelab-${var.region}"
  network                  = google_compute_network.vpc.id
  region                   = var.region
  ip_cidr_range            = "10.10.0.0/24"
  private_ip_google_access = true
}

# One private-services range shared by Memorystore and Cloud SQL.
resource "google_compute_global_address" "psa" {
  name          = "cachelab-psa"
  purpose       = "VPC_PEERING"
  address_type  = "INTERNAL"
  prefix_length = 20
  network       = google_compute_network.vpc.id
}

resource "google_service_networking_connection" "psa" {
  network                 = google_compute_network.vpc.id
  service                 = "servicenetworking.googleapis.com"
  reserved_peering_ranges = [google_compute_global_address.psa.name]
  # Removing the peering while producers still hold addresses fails; the
  # range is released with the network anyway.
  deletion_policy = "ABANDON"
}

# ---------------- Storage ----------------
resource "google_artifact_registry_repository" "images" {
  location      = var.region
  repository_id = "cachelab"
  format        = "DOCKER"
  cleanup_policies {
    id     = "keep-recent"
    action = "KEEP"
    most_recent_versions {
      keep_count = 5
    }
  }
  cleanup_policies {
    id     = "drop-old"
    action = "DELETE"
    condition {
      older_than = "1209600s"
    }
  }
  depends_on = [google_project_service.svc]
}

resource "google_storage_bucket" "results" {
  name                        = "${var.project_id}-results"
  location                    = var.region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = true
}

# Source uploads for Cloud Build; created here so gcloud never has to create
# its own default bucket.
resource "google_storage_bucket" "build" {
  name                        = "${var.project_id}-build"
  location                    = var.region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = true
  lifecycle_rule {
    condition {
      age = 7
    }
    action {
      type = "Delete"
    }
  }
}

# ---------------- Identities ----------------
resource "google_service_account" "build" {
  account_id   = "cachelab-build"
  display_name = "Cache lab image builds"
}

resource "google_service_account" "loadgen" {
  account_id   = "cachelab-loadgen"
  display_name = "Cache lab load generator"
}

resource "google_service_account" "sim" {
  account_id   = "cachelab-sim"
  display_name = "Cache lab simulation sweeps"
}

resource "google_service_account" "grafana" {
  account_id   = "cachelab-grafana"
  display_name = "Cache lab Grafana"
}

locals {
  project_roles = {
    build_logs     = { sa = google_service_account.build.email, role = "roles/logging.logWriter" }
    loadgen_logs   = { sa = google_service_account.loadgen.email, role = "roles/logging.logWriter" }
    loadgen_metric = { sa = google_service_account.loadgen.email, role = "roles/monitoring.metricWriter" }
    sim_logs       = { sa = google_service_account.sim.email, role = "roles/logging.logWriter" }
    grafana_view   = { sa = google_service_account.grafana.email, role = "roles/monitoring.viewer" }
  }
}

resource "google_project_iam_member" "sa" {
  for_each = local.project_roles
  project  = var.project_id
  role     = each.value.role
  member   = "serviceAccount:${each.value.sa}"
}

resource "google_artifact_registry_repository_iam_member" "build_push" {
  repository = google_artifact_registry_repository.images.name
  location   = var.region
  role       = "roles/artifactregistry.writer"
  member     = "serviceAccount:${google_service_account.build.email}"
}

resource "google_storage_bucket_iam_member" "build_source" {
  bucket = google_storage_bucket.build.name
  role   = "roles/storage.objectViewer"
  member = "serviceAccount:${google_service_account.build.email}"
}

resource "google_storage_bucket_iam_member" "results_rw" {
  for_each = {
    loadgen = google_service_account.loadgen.email
    sim     = google_service_account.sim.email
  }
  bucket = google_storage_bucket.results.name
  role   = "roles/storage.objectAdmin"
  member = "serviceAccount:${each.value}"
}
